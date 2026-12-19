"""Farm map server: stores the boundary in farm.geojson and renders vegetation indices via Sentinel Hub.

.env file next to this script:
    SH_CLIENT_ID=sh-...
    SH_CLIENT_SECRET="..."
    SH_PROVIDER=cdse          # or sentinelhub

Run:  python server.py   ->  http://localhost:5000
"""
import base64
import hashlib
import io
import json
import math
import os
import re
import hmac
import threading
import time
from datetime import date, timedelta

import numpy as np
import requests
import tifffile
from dotenv import load_dotenv
from PIL import Image
from scipy import ndimage
from PIL import ImageDraw
from flask import Flask, Response, jsonify, request, send_from_directory

load_dotenv(override=True)  # must run before the settings below are read

HERE = os.path.dirname(os.path.abspath(__file__))
BOUNDARY_FILE = os.path.join(HERE, "farm.geojson")
CACHE_DIR = os.path.join(HERE, "cache")   # saved index images; safe to delete
os.makedirs(CACHE_DIR, exist_ok=True)

PROVIDERS = {
    "sentinelhub": {
        "token": "https://services.sentinel-hub.com/oauth/token",
        "process": "https://services.sentinel-hub.com/api/v1/process",
        "stats": "https://services.sentinel-hub.com/api/v1/statistics",
    },
    "cdse": {
        "token": "https://identity.dataspace.copernicus.eu/auth/realms/CDSE/protocol/openid-connect/token",
        "process": "https://sh.dataspace.copernicus.eu/api/v1/process",
        "stats": "https://sh.dataspace.copernicus.eu/api/v1/statistics",
    },
}
PROVIDER = PROVIDERS[os.environ.get("SH_PROVIDER", "sentinelhub")]

# Colour ramps: [position 0..1, r, g, b]
RAMPS = {
    "veg": [[0.0, 165, 0, 38], [0.2, 244, 109, 67], [0.3, 253, 174, 97], [0.4, 254, 224, 139],
            [0.5, 217, 239, 139], [0.6, 166, 217, 106], [0.7, 102, 189, 99], [0.8, 26, 152, 80],
            [1.0, 0, 104, 55]],
    "water": [[0.0, 140, 81, 10], [0.25, 216, 179, 101], [0.5, 245, 245, 245],
              [0.75, 90, 180, 172], [1.0, 1, 102, 94]],
}

# Sentinel-2 bands: B02 blue, B03 green, B04 red, B05 red edge, B08 NIR, B11 SWIR
INDICES = {
    "ndvi": {
        "label": "NDVI", "ramp": "veg", "min": 0, "max": 1,
        "desc": "General vegetation greenness and vigor.",
        "bands": ["B04", "B08"],
        "formula": "(s.B08 - s.B04) / (s.B08 + s.B04)",
    },
    "savi": {
        "label": "SAVI", "ramp": "veg", "min": 0, "max": 1,
        "desc": "NDVI adjusted for bare soil; better for sparse crops and desert soil.",
        "bands": ["B04", "B08"],
        "formula": "1.5 * (s.B08 - s.B04) / (s.B08 + s.B04 + 0.5)",
    },
    "msavi": {
        "label": "MSAVI", "ramp": "veg", "min": 0, "max": 1,
        "desc": "Soil-adjusted index that corrects itself; good for early growth.",
        "bands": ["B04", "B08"],
        "formula": "(2 * s.B08 + 1 - Math.sqrt((2 * s.B08 + 1) * (2 * s.B08 + 1) - 8 * (s.B08 - s.B04))) / 2",
    },
    "evi": {
        "label": "EVI", "ramp": "veg", "min": 0, "max": 1,
        "desc": "Enhanced vegetation index; doesn't saturate over dense canopy.",
        "bands": ["B02", "B04", "B08"],
        "formula": "2.5 * (s.B08 - s.B04) / (s.B08 + 6 * s.B04 - 7.5 * s.B02 + 1)",
    },
    "fvc": {
        "label": "FVC (fractional cover)", "ramp": "veg", "min": 0, "max": 1,
        "desc": "Share of ground covered by vegetation (0 = bare soil, 1 = full cover), from NDVI.",
        "bands": ["B04", "B08"],
        # Linear mixing model: FVC = (NDVI - NDVI_soil) / (NDVI_veg - NDVI_soil), clamped to 0..1.
        # NDVI_soil = 0.1 (bare sand) and NDVI_veg = 0.8 (full canopy) are starting values; tune for your farm.
        "formula": "Math.min(1, Math.max(0, ((s.B08 - s.B04) / (s.B08 + s.B04) - 0.1) / (0.8 - 0.1)))",
    },
    "lai": {
        "label": "LAI (leaf area)", "ramp": "veg", "min": 0, "max": 6,
        "desc": "Estimated leaf area per m\u00b2 of ground (0 = bare, 6 = very dense canopy).",
        "bands": ["B04", "B08"],
        # Empirical crop formula (Allen et al.): LAI = -ln((0.69 - SAVI) / 0.59) / 0.91, with SAVI (L = 0.1).
        # Approximation from reflectance, not the SNAP neural-network product. Capped at 6.
        "formula": "Math.min(6, -Math.log(Math.max(0.001, 0.69 - 1.1 * (s.B08 - s.B04) / (s.B08 + s.B04 + 0.1)) / 0.59) / 0.91)",
    },
    "fapar": {
        "label": "FAPAR", "ramp": "veg", "min": 0, "max": 1,
        "desc": "Fraction of sunlight the crop absorbs for photosynthesis (0 to 1).",
        "bands": ["B04", "B08"],
        # Empirical linear relation with NDVI: FAPAR = 1.24 * NDVI - 0.168, clamped to 0..1.
        "formula": "Math.min(1, Math.max(0, 1.24 * (s.B08 - s.B04) / (s.B08 + s.B04) - 0.168))",
    },
    "gndvi": {
        "label": "GNDVI", "ramp": "veg", "min": 0, "max": 1,
        "desc": "Uses green instead of red; sensitive to chlorophyll and nitrogen.",
        "bands": ["B03", "B08"],
        "formula": "(s.B08 - s.B03) / (s.B08 + s.B03)",
    },
    "ndre": {
        "label": "NDRE", "ramp": "veg", "min": 0, "max": 0.6,
        "desc": "Red-edge index; chlorophyll and crop health in mid to late growth.",
        "bands": ["B05", "B08"],
        "formula": "(s.B08 - s.B05) / (s.B08 + s.B05)",
    },
    "ndmi": {
        "label": "NDMI", "ramp": "water", "min": -0.4, "max": 0.6,
        "desc": "Moisture in the plant canopy (water stress).",
        "bands": ["B08", "B11"],
        "formula": "(s.B08 - s.B11) / (s.B08 + s.B11)",
    },
    "ndwi": {
        "label": "NDWI", "ramp": "water", "min": -0.5, "max": 0.5,
        "desc": "Open water such as ponds, irrigation channels and wet surfaces.",
        "bands": ["B03", "B08"],
        "formula": "(s.B03 - s.B08) / (s.B03 + s.B08)",
    },
}

EVALSCRIPT_TEMPLATE = """//VERSION=3
function setup() {
  return { input: __BANDS__, output: { bands: 4 } };
}
const stops = __STOPS__;
function ramp(t) {
  if (t <= stops[0][0]) return stops[0].slice(1);
  for (let i = 1; i < stops.length; i++) {
    if (t <= stops[i][0]) {
      const a = stops[i - 1], b = stops[i];
      const f = (t - a[0]) / (b[0] - a[0]);
      return [a[1] + f * (b[1] - a[1]), a[2] + f * (b[2] - a[2]), a[3] + f * (b[3] - a[3])];
    }
  }
  return stops[stops.length - 1].slice(1);
}
function evaluatePixel(s) {
  let v = __FORMULA__;
  if (!isFinite(v)) v = __MIN__;
  const t = Math.min(1, Math.max(0, (v - (__MIN__)) / ((__MAX__) - (__MIN__))));
  const c = ramp(t);
  return [c[0] / 255, c[1] / 255, c[2] / 255, s.dataMask];
}
"""


def build_evalscript(idx):
    return (
        EVALSCRIPT_TEMPLATE
        .replace("__BANDS__", json.dumps(idx["bands"] + ["dataMask"]))
        .replace("__STOPS__", json.dumps(RAMPS[idx["ramp"]]))
        .replace("__FORMULA__", idx["formula"])
        .replace("__MIN__", str(idx["min"]))
        .replace("__MAX__", str(idx["max"]))
    )


app = Flask(__name__)

# Optional password. Set BUSTAN_PASSWORD in .env to ask for it before anything
# loads (needed when sharing through ngrok). Leave it empty for local use.
APP_PASSWORD = os.environ.get("BUSTAN_PASSWORD", "")


# ---------------- Visit log: which farm each visitor tried and what the app answered ----------------
# One JSON line per event in LOG_DIR/events.jsonl, also printed to the console (the host's log viewer).
# No names, no IP addresses: only the random farm id the browser makes, the outline and the results.
LOG_DIR = os.environ.get("BUSTAN_LOG_DIR", os.path.join(HERE, "logs"))
LOG_TOKEN = os.environ.get("BUSTAN_LOG_TOKEN", "")      # set it to download the log at /api/log?token=...
_log_lock = threading.Lock()


def log_event(kind, **data):
    rec = {"t": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "farm_id": farm_id(), "event": kind, **data}
    line = json.dumps(rec, ensure_ascii=False)
    print("EVENT " + line, flush=True)
    try:
        with _log_lock:
            os.makedirs(LOG_DIR, exist_ok=True)
            with open(os.path.join(LOG_DIR, "events.jsonl"), "a") as f:
                f.write(line + "\n")
    except OSError:
        pass


def _results_of(path, d):
    """The few numbers a visitor saw, from an API answer (images left out)."""
    if path == "/api/crowns":
        return {"palms": d.get("palms"), "fgc": d.get("fgc"), "expected_palms": d.get("expected_palms"), "area_ha": d.get("area_ha")}
    if path == "/api/waterstress":
        w = d.get("water") or {}
        return {"state": d.get("state"), "palms": w.get("palms"), "fgc": w.get("fgc"),
                "litres_palm_day": w.get("litres_palm_day"), "m3_week": w.get("target_m3_week"),
                "n_blocks": (w.get("blocks") or {}).get("n_blocks"), "error": d.get("water_error")}
    if path == "/api/water-year":
        sv = d.get("saving") or {}
        return {"year": d.get("year"), "saving_m3": sv.get("m3"), "saving_pct": sv.get("pct"), "palms": d.get("palms")}
    if path == "/api/fgc-s2":
        return {"fgc": d.get("fgc"), "date": d.get("date")}
    return {}


@app.after_request
def log_results(resp):
    if request.path in ("/api/crowns", "/api/waterstress", "/api/water-year", "/api/fgc-s2") and resp.is_json:
        try:
            d = resp.get_json(silent=True) or {}
            if resp.status_code >= 400:
                log_event("error", api=request.path, status=resp.status_code, error=str(d.get("error"))[:300])
            else:
                log_event("result", api=request.path, **_results_of(request.path, d))
        except Exception:
            pass
    return resp


@app.post("/api/event")
def post_event():
    d = request.get_json(silent=True) or {}
    kind = str(d.get("event", ""))[:40]
    if kind in ("open", "tab", "layer"):
        log_event(kind, value=str(d.get("value", ""))[:60])
    return jsonify(ok=True)


@app.get("/api/log")
def get_log():
    if not LOG_TOKEN or not hmac.compare_digest(request.args.get("token", "").encode(), LOG_TOKEN.encode()):
        return jsonify(error="not found"), 404
    path = os.path.join(LOG_DIR, "events.jsonl")
    if not os.path.exists(path):
        return Response("", mimetype="application/x-ndjson")
    return send_from_directory(LOG_DIR, "events.jsonl", mimetype="application/x-ndjson", as_attachment=True)


@app.get("/healthz")
def healthz():                                   # for the host's health check; reveals nothing
    return "ok"


@app.before_request
def require_password():
    if not APP_PASSWORD or request.path == "/healthz":
        return None
    auth = request.authorization
    ok = (auth is not None and auth.password is not None
          and hmac.compare_digest(auth.password.encode(), APP_PASSWORD.encode()))
    if ok:
        return None
    return Response("Password needed.", 401,
                    {"WWW-Authenticate": 'Basic realm="Bustan"'})


_token = {"value": None, "expires": 0}


def get_token():
    if _token["value"] and time.time() < _token["expires"] - 60:
        return _token["value"]
    cid, secret = os.environ.get("SH_CLIENT_ID"), os.environ.get("SH_CLIENT_SECRET")
    if not cid or not secret:
        raise RuntimeError("Set SH_CLIENT_ID and SH_CLIENT_SECRET in your .env file.")
    r = requests.post(
        PROVIDER["token"],
        data={"grant_type": "client_credentials", "client_id": cid, "client_secret": secret},
        timeout=30,
    )
    if not r.ok:
        raise RuntimeError(f"Token error {r.status_code}: {r.text}")
    data = r.json()
    _token["value"] = data["access_token"]
    _token["expires"] = time.time() + data.get("expires_in", 3600)
    return _token["value"]


# Each visitor's browser keeps its own farm and sends a random id with every request (header X-Farm-Id), so
# visitors never overwrite each other's farm. Without the header (local use, scripts) the farm is farm.geojson.
FARMS_DIR = os.path.join(HERE, "farms")         # one outline per visitor; the browser re-sends it if this is wiped
_FARM_ID = re.compile(r"^[A-Za-z0-9-]{8,64}$")


def farm_id():
    fid = request.headers.get("X-Farm-Id", "") if request else ""
    return fid if _FARM_ID.match(fid) else None


def boundary_file():
    fid = farm_id()
    return os.path.join(FARMS_DIR, fid + ".geojson") if fid else BOUNDARY_FILE


def read_boundary():
    path = boundary_file()
    if not os.path.exists(path):
        return {"type": "FeatureCollection", "features": []}
    with open(path) as f:
        return json.load(f)


@app.get("/")
def index():
    return send_from_directory(HERE, "index.html")


@app.get("/api/boundary")
def get_boundary():
    return jsonify(read_boundary())


@app.put("/api/boundary")
def put_boundary():
    new = request.get_json(force=True)
    if not isinstance(new, dict) or new.get("type") != "FeatureCollection" or len(json.dumps(new)) > 200_000:
        return jsonify(error="Send the farm as a GeoJSON FeatureCollection."), 400
    path = boundary_file()
    if path == BOUNDARY_FILE:
        old = read_boundary()
        if old.get("features") and old != new:      # keep one backup, so an example or a redraw never loses a saved farm
            with open(os.path.join(HERE, "farm.previous.geojson"), "w") as f:
                json.dump(old, f)
    else:
        os.makedirs(FARMS_DIR, exist_ok=True)
    with open(path, "w") as f:
        json.dump(new, f)
    src = request.args.get("source", "")
    log_event("farm", source=src[:20] if re.match(r"^[a-z0-9-]*$", src) else "", farm=new)
    return jsonify(ok=True)


@app.get("/api/indices")
def list_indices():
    return jsonify([
        {"key": k, "label": v["label"], "desc": v["desc"], "ramp": v["ramp"],
         "min": v["min"], "max": v["max"]}
        for k, v in INDICES.items() if k in ("ndvi", "savi", "ndmi")      # only the layers that matter for the farmer tabs
    ])


@app.get("/api/index.png")
def index_image():
    key = request.args.get("index", "ndvi")
    date_from, date_to = request.args.get("from"), request.args.get("to")
    if key not in INDICES:
        return jsonify(error=f"Unknown index '{key}'."), 400
    if not date_from or not date_to:
        return jsonify(error="Pick a start and end date."), 400

    features = read_boundary().get("features", [])
    if not features:
        return jsonify(error="Draw your farm boundary first."), 400
    geometry = features[0]["geometry"]

    coords = geometry["coordinates"][0]
    lons, lats = [c[0] for c in coords], [c[1] for c in coords]
    west, east, south, north = min(lons), max(lons), min(lats), max(lats)

    # ~10 m per pixel (Sentinel-2 resolution), capped at the API limit of 2500 px
    mid_lat = (north + south) / 2
    width_m = (east - west) * 111320 * math.cos(math.radians(mid_lat))
    height_m = (north - south) * 110540
    scale = min(1.0, 2500 / max(width_m / 10, height_m / 10, 1))
    width = max(1, int(width_m / 10 * scale))
    height = max(1, int(height_m / 10 * scale))

    payload = {
        "input": {
            "bounds": {
                "bbox": [west, south, east, north],
                "geometry": geometry,
                "properties": {"crs": "http://www.opengis.net/def/crs/EPSG/0/4326"},
            },
            "data": [{
                "type": "sentinel-2-l2a",
                "dataFilter": {
                    "timeRange": {"from": f"{date_from}T00:00:00Z", "to": f"{date_to}T23:59:59Z"},
                    "maxCloudCoverage": 30,
                    "mosaickingOrder": "leastCC",
                },
            }],
        },
        "output": {
            "width": width,
            "height": height,
            "responses": [{"identifier": "default", "format": {"type": "image/png"}}],
        },
        "evalscript": build_evalscript(INDICES[key]),
    }

    # Same request (index, dates, boundary, formula) -> reuse the saved image, no Sentinel Hub call
    cache_key = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    cache_path = os.path.join(CACHE_DIR, cache_key + ".png")
    if os.path.exists(cache_path) and not request.args.get("refresh"):
        with open(cache_path, "rb") as f:
            return Response(f.read(), mimetype="image/png",
                            headers={"Cache-Control": "no-store", "X-Cache": "HIT"})

    try:
        r = requests.post(
            PROVIDER["process"],
            headers={"Authorization": f"Bearer {get_token()}"},
            json=payload,
            timeout=120,
        )
    except Exception as e:
        return jsonify(error=str(e)), 500

    if r.status_code != 200:
        return jsonify(error=f"Sentinel Hub error {r.status_code}: {r.text[:300]}"), 502
    with open(cache_path, "wb") as f:
        f.write(r.content)
    return Response(r.content, mimetype="image/png",
                    headers={"Cache-Control": "no-store", "X-Cache": "MISS"})


# ---------------- Management zones ----------------
ZONES = [
    {"zone": 1, "label": "High", "action": "Maintain current management", "color": (46, 139, 74)},
    {"zone": 2, "label": "Medium", "action": "Monitor and investigate", "color": (242, 212, 92)},
    {"zone": 3, "label": "Low", "action": "Prioritize field inspection", "color": (217, 83, 79)},
]

# Colours for the farmer's Crop health map: dark green = dense cover, sand = sparse cover (no good/bad red)
COVER_COLORS = {1: (27, 94, 54), 2: (125, 178, 86), 3: (224, 205, 150)}
# Colours (with see-through amount) for the plant-moisture map: blue-green = more moisture, near-clear = middle, brown = less
MOISTURE_COLORS = {1: (53, 151, 143, 205), 2: (245, 245, 245, 70), 3: (140, 81, 10, 205)}

# Returns [value, valid]. Clouds, cloud shadow and snow (SCL 3, 8, 9, 10, 11) are marked invalid.
ZONE_EVALSCRIPT = """//VERSION=3
function setup() {
  return { input: __BANDS__, output: { bands: 2, sampleType: "FLOAT32" } };
}
function evaluatePixel(s) {
  const bad = [3, 8, 9, 10, 11].indexOf(s.SCL) >= 0;
  const v = __FORMULA__;
  const ok = s.dataMask === 1 && !bad && isFinite(v);
  return [ok ? v : 0, ok ? 1 : 0];
}
"""


def zone_evalscript(idx, veg_only=False):
    """veg_only: count only vegetated pixels (NDVI >= VEG_MIN), so bare sand and buildings are left out of the zones."""
    bands = list(idx["bands"])
    extra = ""
    if veg_only:
        for b in ("B04", "B08"):
            if b not in bands:
                bands.append(b)
        extra = f" && ((s.B08 - s.B04) / (s.B08 + s.B04)) >= {VEG_MIN}"
    return (ZONE_EVALSCRIPT
            .replace("__BANDS__", json.dumps(bands + ["SCL", "dataMask"]))
            .replace("__FORMULA__", idx["formula"])
            .replace("!bad && isFinite(v)", "!bad && isFinite(v)" + extra))


def fetch_cached(payload, ext, force=False, url=None):
    """POST to the Process API, or reuse the saved response for an identical request."""
    key = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    path = os.path.join(CACHE_DIR, f"{key}.{ext}")
    if os.path.exists(path) and not force:
        with open(path, "rb") as f:
            return f.read(), "HIT"
    r = requests.post(
        url or PROVIDER["process"],
        headers={"Authorization": f"Bearer {get_token()}"},
        json=payload,
        timeout=120,
    )
    if r.status_code != 200:
        raise RuntimeError(f"Sentinel Hub error {r.status_code}: {r.text[:300]}")
    with open(path, "wb") as f:
        f.write(r.content)
    return r.content, "MISS"


def classify_zones(content, idx, method, width_m, height_m, palette="risk"):
    arr = tifffile.imread(io.BytesIO(content)).astype("float32")
    if arr.ndim == 3 and arr.shape[0] == 2 and arr.shape[2] != 2:
        arr = np.moveaxis(arr, 0, -1)
    if arr.ndim != 3 or arr.shape[2] < 2:
        raise ValueError("Unexpected image format from Sentinel Hub.")

    val, valid = arr[..., 0], arr[..., 1] > 0.5
    H, W = valid.shape
    n_valid = int(valid.sum())
    if n_valid < 9:
        raise ValueError("Not enough clear pixels in this date range. Try a longer range.")

    # Smooth the field: upsample bilinearly, then blur lightly, so zones are patches not pixels
    up = max(1, min(4, 2000 // max(H, W)))
    filled = np.where(valid, val, val[valid].mean())
    smooth = ndimage.zoom(filled, up, order=1)
    smooth = ndimage.gaussian_filter(smooth, sigma=up * 0.5)
    valid_up = ndimage.zoom(valid.astype(np.uint8), up, order=0).astype(bool)
    v = smooth[valid_up]

    if method == "quantile":                       # equal thirds of the field
        hi, lo = np.percentile(v, [200 / 3, 100 / 3])
    else:                                          # relative to the field average: mean +/- 0.5 SD
        m, sd = v.mean(), v.std()
        hi, lo = m + 0.5 * sd, m - 0.5 * sd
    cls = np.where(smooth >= hi, 1, np.where(smooth >= lo, 2, 3)).astype(np.uint8)

    spread = np.percentile(v, 90) - np.percentile(v, 10)
    uniform = bool(spread < 0.05 * (idx["max"] - idx["min"]))

    cell_m2 = (width_m / (W * up)) * (height_m / (H * up))
    total = int(valid_up.sum())
    rgba = np.zeros((H * up, W * up, 4), np.uint8)
    stats = []
    for z in ZONES:
        mask = valid_up & (cls == z["zone"])
        n = int(mask.sum())
        col, alpha = z["color"], 205
        if palette == "cover":
            col = COVER_COLORS[z["zone"]]
        elif palette == "moisture":
            *col, alpha = MOISTURE_COLORS[z["zone"]]
            col = tuple(col)
        rgba[mask] = (*col, alpha)
        stats.append({
            "zone": z["zone"], "label": z["label"], "action": z["action"],
            "color": "#%02x%02x%02x" % col,
            "area_ha": n * cell_m2 / 10000,
            "pct": 100 * n / total,
            "mean": float(smooth[mask].mean()) if n else None,
        })

    buf = io.BytesIO()
    Image.fromarray(rgba, "RGBA").save(buf, "PNG")
    return {
        "image": "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode(),
        "zones": stats,
        "thresholds": {"high_above": float(hi), "low_below": float(lo)},
        "uniform": uniform,
        "pixels": n_valid,
    }


@app.get("/api/zones")
def zones():
    key = request.args.get("index", "ndvi")
    method = request.args.get("method", "std")
    date_from, date_to = request.args.get("from"), request.args.get("to")
    if key not in INDICES:
        return jsonify(error=f"Unknown index '{key}'."), 400
    if not date_from or not date_to:
        return jsonify(error="Pick a start and end date."), 400
    features = read_boundary().get("features", [])
    if not features:
        return jsonify(error="Draw your farm boundary first."), 400
    geometry = features[0]["geometry"]
    idx = INDICES[key]

    coords = geometry["coordinates"][0]
    lons, lats = [c[0] for c in coords], [c[1] for c in coords]
    west, east, south, north = min(lons), max(lons), min(lats), max(lats)
    mid_lat = (north + south) / 2
    width_m = (east - west) * 111320 * math.cos(math.radians(mid_lat))
    height_m = (north - south) * 110540
    scale = min(1.0, 2500 / max(width_m / 10, height_m / 10, 1))
    width, height = max(1, int(width_m / 10 * scale)), max(1, int(height_m / 10 * scale))

    payload = {
        "input": {
            "bounds": {
                "bbox": [west, south, east, north],
                "geometry": geometry,
                "properties": {"crs": "http://www.opengis.net/def/crs/EPSG/0/4326"},
            },
            "data": [{
                "type": "sentinel-2-l2a",
                "dataFilter": {
                    "timeRange": {"from": f"{date_from}T00:00:00Z", "to": f"{date_to}T23:59:59Z"},
                    "maxCloudCoverage": 30,
                    "mosaickingOrder": "leastCC",
                },
            }],
        },
        "output": {
            "width": width, "height": height,
            "responses": [{"identifier": "default", "format": {"type": "image/tiff"}}],
        },
        "evalscript": zone_evalscript(idx, veg_only=request.args.get("veg") == "1"),
    }

    try:
        content, cache_state = fetch_cached(payload, "tif", bool(request.args.get("refresh")))
        result = classify_zones(content, idx, method, width_m, height_m,
                                request.args.get("palette") if request.args.get("palette") in ("cover", "moisture") else "risk")
    except ValueError as e:
        return jsonify(error=str(e)), 422
    except Exception as e:
        return jsonify(error=str(e)), 502
    result.update(index={"key": key, "label": idx["label"]}, method=method, cache=cache_state)
    return jsonify(result)


# ---------------- Palm crowns from high-resolution imagery ----------------
# Esri World Imagery (the map's satellite layer), zoom 18: about 0.55 m per pixel here, so one crown is 100-250 pixels.
# Crown pixels are green/teal and dark (sand and shadow on sand are grey-brown, tracks, roofs and water are pale), or, where the
# photo is hazy, darker and at least as green as their surroundings (about 25 m around).
# Palms are counted as the peaks of a smoothed "crown-ness" score at least CROWN_SEP_M apart: crowns are darkest at their centre.
# The planting grid comes from the counted palms (the two most common neighbour directions and spacings); the grid times the
# planted area gives the number of palms the farm would hold if every grid spot had one.
# Fractional ground cover FGC = crown cover x (1 - light through the fronds); areas with local FGC above PRUNE_FGC are very
# dense canopy where pruning fronds could lower water use (Al-Muaini et al. 2019, Agric. Water Manage. 223).
CROWN_ZOOM = 18
FROND_GAP = 0.125                # 10 to 15% of light passes through a crown
PRUNE_FGC = 0.7
PRUNE_WINDOW_PALMS = 3           # local FGC is measured over about 3 x 3 palms
CROWN_TEAL, CROWN_DARK = 0.25, 110
CROWN_SEP_M = 5.0
CROWN_MAX_TILES = 400            # about 150 ha; larger outlines are refused
FGC_BINS = [0.3, 0.5, PRUNE_FGC]                               # map classes: under 30%, 30-50%, 50-70%, over 70%
FGC_COLORS = [(229, 245, 224), (161, 217, 155), (65, 171, 93), (0, 90, 50)]     # light to dark green
MASK_COLOR = (148, 0, 211)       # palm crowns: purple
ESRI_TILE = "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}"
_crown_cache = {}
_crown_centres = {}              # outline -> palm centres (row, col) in the crown frame
_crown_masks = {}                # outline -> crown pixels inside the outline, in the crown frame


def esri_tile(z, x, y):
    """One imagery tile, saved under cache/esri so each is downloaded once."""
    path = os.path.join(CACHE_DIR, "esri", str(z), str(x), f"{y}.jpg")
    if os.path.exists(path):
        with open(path, "rb") as f:
            return f.read()
    r = requests.get(ESRI_TILE.format(z=z, x=x, y=y), timeout=30, headers={"User-Agent": "farm-map"})
    r.raise_for_status()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(r.content)
    return r.content


def crown_map(ring):
    """Crown overlay (crowns green, counted palms marked), its map bounds, the palm count and crown cover inside the outline."""
    key = hashlib.sha256(json.dumps([ring, CROWN_ZOOM, CROWN_TEAL, CROWN_DARK, CROWN_SEP_M]).encode()).hexdigest()
    if key in _crown_cache:
        return _crown_cache[key]
    Z, n = CROWN_ZOOM, 2 ** CROWN_ZOOM
    def xy(lon, lat):
        return (lon + 180) / 360 * n * 256, (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n * 256
    def lonlat(px, py):
        return px / (n * 256) * 360 - 180, math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * py / (n * 256)))))
    pts = np.array([xy(c[0], c[1]) for c in ring])
    x0, y0 = np.floor(pts.min(0)).astype(int) - 2
    x1, y1 = np.ceil(pts.max(0)).astype(int) + 2
    tx0, ty0, tx1, ty1 = x0 // 256, y0 // 256, x1 // 256, y1 // 256
    if (tx1 - tx0 + 1) * (ty1 - ty0 + 1) > CROWN_MAX_TILES:
        raise ValueError("This farm is too large to count palms on (over about 150 ha). Draw a smaller block.")
    mosaic = Image.new("RGB", ((tx1 - tx0 + 1) * 256, (ty1 - ty0 + 1) * 256))
    for tx in range(tx0, tx1 + 1):
        for ty in range(ty0, ty1 + 1):
            mosaic.paste(Image.open(io.BytesIO(esri_tile(Z, tx, ty))).convert("RGB"), ((tx - tx0) * 256, (ty - ty0) * 256))
    a = np.asarray(mosaic.crop((x0 - tx0 * 256, y0 - ty0 * 256, x1 - tx0 * 256, y1 - ty0 * 256))).astype("float32")
    if a.size == 0 or float(a.std()) < 2:
        raise ValueError("No high-resolution image is available for this farm.")
    H, W = a.shape[:2]
    poly = Image.new("1", (W, H), 0)
    ImageDraw.Draw(poly).polygon([(float(px - x0), float(py - y0)) for px, py in pts], fill=1)
    inside = np.asarray(poly, bool)
    if inside.sum() < 50:
        raise ValueError("The farm outline is too small to count palms.")
    mpp = 156543.03392 * math.cos(math.radians(sum(c[1] for c in ring) / len(ring))) / n
    R, G, B = a[..., 0], a[..., 1], a[..., 2]
    bright = (R + G + B) / 3
    teal = ((G + B) / 2 - R) / (R + G + B + 1) * 3
    w = max(3, int(25 / mpp))
    local = (bright < 0.9 * ndimage.uniform_filter(bright, w)) & (teal > ndimage.uniform_filter(teal, w) - 0.05) & (teal > 0.1) & (bright < 120)
    crown = ndimage.binary_opening(((teal > CROWN_TEAL) & (bright < CROWN_DARK)) | local, iterations=1)
    score = ndimage.gaussian_filter(np.clip(teal, 0, None) * np.clip(1 - bright / 140, 0, None), 1.2 / mpp)
    sep_px = max(3, int(round(CROWN_SEP_M / mpp)))
    peaks = (score == ndimage.maximum_filter(score, size=sep_px)) & ndimage.binary_erosion(crown, iterations=1) & inside
    lab, palms = ndimage.label(peaks)
    centres = ndimage.center_of_mass(peaks, lab, range(1, palms + 1)) if palms else []
    cover = float(crown[inside].mean())
    grid = planting_grid(np.array(centres) * mpp) if palms >= 12 else None
    step_m = math.sqrt(grid["cell_m2"]) if grid else 7.5
    planted = ndimage.binary_closing(ndimage.binary_dilation(crown & inside, iterations=max(1, int(step_m / 2 / mpp))),
                                     iterations=max(1, int(step_m / mpp))) & inside
    planted_m2 = float(planted.sum()) * mpp * mpp
    expected = planted_m2 / grid["cell_m2"] if grid else None
    # local FGC over about 3 x 3 palms, inside the outline only
    win = max(3, int(PRUNE_WINDOW_PALMS * step_m / mpp)) | 1
    inside_f = ndimage.uniform_filter(inside.astype("float32"), win)
    local_fgc = ndimage.uniform_filter((crown & inside).astype("float32"), win) / np.maximum(inside_f, 1e-6) * (1 - FROND_GAP)
    prune = (local_fgc > PRUNE_FGC) & planted
    prune = ndimage.binary_opening(prune, iterations=max(1, int(step_m / 2 / mpp)))       # drop patches smaller than a palm or two
    prune_m2 = float(prune.sum()) * mpp * mpp

    mask = np.zeros((H, W, 4), np.uint8)                            # layer: palm crowns
    mask[crown & inside] = (*MASK_COLOR, 200)
    dots = np.zeros((H, W, 4), np.uint8)                            # layer: counted palms, white dot with a dark ring
    for cy, cx in centres:
        cy, cx = int(round(cy)), int(round(cx))
        dots[max(0, cy - 2):cy + 3, max(0, cx - 2):cx + 3] = (20, 20, 20, 255)
        dots[max(0, cy - 1):cy + 2, max(0, cx - 1):cx + 2] = (255, 255, 255, 255)
    fgc_img = fgc_rgba(local_fgc, inside)                           # layer: canopy cover (FGC) over about 3 x 3 palms
    edge = prune & ~ndimage.binary_erosion(prune, iterations=2)
    fgc_img[edge] = (255, 140, 0, 255)                              # with an orange edge round areas that might benefit from pruning
    west, north = lonlat(x0, y0)
    east, south = lonlat(x1, y1)
    area_ha = ring_area_m2(ring) / 10000
    step = max(1, int(round(2 / mpp)))                              # FGC every ~2 m for "tap the map", in percent (-1 outside)
    grid_pct = np.where(inside, np.round(local_fgc * 100), -1)[step // 2::step, step // 2::step].astype(int)
    out = {"layers": {"mask": png_uri(mask), "dots": png_uri(dots), "fgc": png_uri(fgc_img)},
           "fgc_grid": {"values": grid_pct.tolist(), "rows": int(grid_pct.shape[0]), "cols": int(grid_pct.shape[1]), "step_px": step, "height_px": H, "width_px": W},
           "bounds": [[south, west], [north, east]], "palms": int(palms), "area_ha": area_ha,
           "palms_per_ha": palms / area_ha if area_ha else None, "crown_cover": cover,
           "fgc": cover * (1 - FROND_GAP), "grid": grid, "planted_ha": planted_m2 / 10000,
           "expected_palms": int(round(expected)) if expected else None,
           "prune_ha": prune_m2 / 10000, "prune_pct": 100 * prune_m2 / (planted_m2 or 1), "prune_fgc": PRUNE_FGC,
           "m_per_pixel": mpp, "source": "Esri World Imagery"}
    _crown_cache[key] = out
    _crown_centres[json.dumps(ring)] = np.array(centres) if palms else np.zeros((0, 2))
    _crown_masks[json.dumps(ring)] = crown & inside
    return out


def png_uri(rgba):
    buf = io.BytesIO()
    Image.fromarray(rgba, "RGBA").save(buf, "PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


def fgc_rgba(fgc, shown, alpha=190):
    """FGC map in FGC_BINS classes, green from light (open) to dark (dense); clear where shown is False."""
    cls = np.digitize(fgc, FGC_BINS)
    rgba = np.zeros((*fgc.shape, 4), np.uint8)
    for i, col in enumerate(FGC_COLORS):
        rgba[shown & (cls == i)] = (*col, alpha)
    return rgba


def planting_grid(c):
    """Planting grid from palm centres in metres (y, x): the two most common neighbour directions and their spacings."""
    from scipy.spatial import cKDTree
    _, idx = cKDTree(c).query(c, k=5)
    vec = (c[idx[:, 1:]] - c[:, None, :]).reshape(-1, 2)
    length = np.hypot(vec[:, 0], vec[:, 1])
    ang = np.degrees(np.arctan2(vec[:, 0], vec[:, 1])) % 180
    ok = (length > 2) & (length < 15)
    length, ang = length[ok], ang[ok]
    if len(length) < 20:
        return None
    def apart(a, b):
        d = np.abs(a - b) % 180
        return np.minimum(d, 180 - d)
    def peak(sel):
        h, e = np.histogram(ang[sel], bins=36, range=(0, 180))
        h = h + np.roll(h, 1) + np.roll(h, -1)
        return (e[np.argmax(h)] + 2.5) % 180
    a1 = peak(np.ones(len(ang), bool))
    s1 = float(np.median(length[apart(ang, a1) < 12]))
    far = apart(ang, a1) > 45
    if far.sum() < 10:
        return None
    a2 = peak(far)
    near2 = apart(ang, a2) < 12
    if near2.sum() < 5:
        return None
    s2 = float(np.median(length[near2]))
    between = float(apart(a1, a2))
    cell = s1 * s2 * math.sin(math.radians(between))
    return {"spacing_m": sorted([round(s1, 1), round(s2, 1)]), "angle_deg": round(between), "cell_m2": cell, "palms_per_ha": 10000 / cell,
            "dir_deg": [float(a1), float(a2)], "step_m": [s1, s2]}


@app.get("/api/crowns")
def crowns():
    features = read_boundary().get("features", [])
    if not features:
        return jsonify(error="Draw your farm boundary first."), 400
    try:
        return jsonify(crown_map(features[0]["geometry"]["coordinates"][0]))
    except ValueError as e:
        return jsonify(error=str(e)), 422
    except Exception as e:
        return jsonify(error=f"Could not get the high-resolution image: {e}"), 502


# Canopy cover from Sentinel-2 (10 m pixels): greenness (NDVI) of the newest clear photo of the last S2_DAYS, turned into FGC with a
# straight line fitted to FGC measured on the high-resolution photo, averaged over 30 m blocks on three Al Dhafra farms
# (240 blocks, r = 0.77, typical error +/- 0.13). The line is the same for every farm.
S2_DAYS = 60
S2_FGC_A, S2_FGC_B = -0.06, 1.23           # FGC = A + B x NDVI
S2_CHECK_PHOTOS = 5              # the newest photo is compared with up to 5 recent clear photos ...
S2_ODD_NDVI = 0.08               # ... and skipped if its farm greenness is this far from their median
S2_EVALSCRIPT = """//VERSION=3
function setup() { return { input: ["B04", "B08", "SCL", "dataMask"], output: { bands: 2, sampleType: "FLOAT32" } }; }
function evaluatePixel(s) {
  const bad = [0, 1, 3, 8, 9, 10, 11].indexOf(s.SCL) >= 0;
  const v = (s.B08 - s.B04) / (s.B08 + s.B04);
  const ok = s.dataMask === 1 && !bad && isFinite(v);
  return [ok ? v : 0, ok ? 1 : 0];
}"""


def s2_scenes(bbox, start, end):
    """Sentinel-2 photos over a box between two dates, newest first: [(date, cloud cover % of the whole 110 km tile)]."""
    key = ("scenes", tuple(round(v, 5) for v in bbox), str(start), str(end))
    if key in _s2_scene_cache:
        return _s2_scene_cache[key]
    r = requests.post(PROVIDER["process"].replace("/process", "/catalog/1.0.0/search"), timeout=60,
                      headers={"Authorization": f"Bearer {get_token()}"},
                      json={"bbox": bbox, "datetime": f"{start}T00:00:00Z/{end}T23:59:59Z", "collections": ["sentinel-2-l2a"],
                            "limit": 100, "fields": {"include": ["properties.datetime", "properties.eo:cloud_cover"], "exclude": []}})
    r.raise_for_status()
    out = sorted({(f["properties"]["datetime"][:10], float(f["properties"].get("eo:cloud_cover") or 0))
                  for f in r.json().get("features", [])}, reverse=True)
    _s2_scene_cache[key] = out
    return out


_s2_scene_cache = {}


def s2_fgc(geometry, end=None):
    """Canopy cover from the newest clear Sentinel-2 photo up to `end` (today by default), looking back S2_DAYS days."""
    ring = geometry["coordinates"][0]
    lons, lats = [c[0] for c in ring], [c[1] for c in ring]
    west, east, south, north = min(lons), max(lons), min(lats), max(lats)
    mid_lat = (north + south) / 2
    width_m, height_m = (east - west) * 111320 * math.cos(math.radians(mid_lat)), (north - south) * 110540
    w, h = max(1, round(width_m / 10)), max(1, round(height_m / 10))
    end = end or date.today()
    start = end - timedelta(days=S2_DAYS)
    expected_px = ring_area_m2(ring) / 100

    def fetch(a, b, order):
        payload = {
            "input": {
                "bounds": {"bbox": [west, south, east, north], "geometry": geometry,
                           "properties": {"crs": "http://www.opengis.net/def/crs/EPSG/0/4326"}},
                "data": [{"type": "sentinel-2-l2a", "dataFilter": {
                    "timeRange": {"from": f"{a}T00:00:00Z", "to": f"{b}T23:59:59Z"},
                    "maxCloudCoverage": 30, "mosaickingOrder": order}}],
            },
            "output": {"width": w, "height": h, "responses": [{"identifier": "default", "format": {"type": "image/tiff"}}]},
            "evalscript": S2_EVALSCRIPT,
        }
        arr = tifffile.imread(io.BytesIO(fetch_cached(payload, "tif")[0])).astype("float32")
        if arr.ndim == 3 and arr.shape[0] == 2 and arr.shape[2] != 2:
            arr = np.moveaxis(arr, 0, -1)
        return arr[..., 0], arr[..., 1] > 0.5

    photo_date, ndvi, ok = None, None, None
    try:                                                              # newest photo that is clear over the whole farm and agrees with
        clear = []                                                    # the photos before it (a faulty photo can read far too green)
        for day, cloud in s2_scenes([west, south, east, north], start, end):
            if cloud > 30:
                continue
            nd, good = fetch(day, day, "mostRecent")
            if good.sum() >= 0.9 * expected_px:
                clear.append((day, nd, good, float(nd[good].mean())))
            if len(clear) >= S2_CHECK_PHOTOS:
                break
        if clear:
            typical = float(np.median([c_[3] for c_ in clear]))
            for day, nd, good, mean in clear:
                if abs(mean - typical) <= S2_ODD_NDVI:
                    photo_date, ndvi, ok = day, nd, good
                    break
    except Exception:
        pass
    if ndvi is None:                                                  # else the least cloudy pixels of the period
        ndvi, ok = fetch(start, end, "leastCC")
    if ok.sum() < 4:
        raise ValueError("Not enough clear Sentinel-2 pixels over your farm in the last two months.")
    fgc = np.clip(S2_FGC_A + S2_FGC_B * ndvi, 0, 1)
    up = max(1, min(8, 800 // max(fgc.shape)))                      # enlarge without smoothing, so the 10 m pixels stay visible
    img = fgc_rgba(np.kron(fgc, np.ones((up, up))), np.kron(ok, np.ones((up, up), bool)))
    grid_pct = np.where(ok, np.round(fgc * 100), -1).astype(int)
    return {"image": png_uri(img), "bounds": [[south, west], [north, east]], "fgc": float(fgc[ok].mean()),
            "dense_pct": float(100 * (fgc[ok] > PRUNE_FGC).mean()), "pixels": int(ok.sum()), "pixel_m": 10,
            "fgc_grid": {"values": grid_pct.tolist(), "rows": int(h), "cols": int(w)},
            "date": photo_date, "date_from": photo_date or str(start), "date_to": photo_date or str(end), "fit": {"a": S2_FGC_A, "b": S2_FGC_B}}


@app.get("/api/fgc-s2")
def fgc_s2():
    features = read_boundary().get("features", [])
    if not features:
        return jsonify(error="Draw your farm boundary first."), 400
    try:
        return jsonify(s2_fgc(features[0]["geometry"]))
    except ValueError as e:
        return jsonify(error=str(e)), 422
    except Exception as e:
        return jsonify(error=str(e)), 502


# ---------------- Farm settings and weather (the water stress method is being redefined; nothing is calculated here now) ----------------
SETTINGS_FILE = os.path.join(HERE, "farm_settings.json")   # the farm's weekly irrigation, entered once


VEG_MIN = 0.2                    # Crop health zones: count only vegetated pixels (NDVI >= this) when asked, so bare sand and buildings are left out


def settings_file():
    fid = farm_id()
    return os.path.join(FARMS_DIR, fid + ".settings.json") if fid else SETTINGS_FILE


def read_settings():
    path = settings_file()
    if not os.path.exists(path):
        return {}
    with open(path) as f:
        return json.load(f)


@app.get("/api/farm-settings")
def get_farm_settings():
    return jsonify(read_settings())


@app.put("/api/farm-settings")
def put_farm_settings():
    data = request.get_json(force=True) or {}
    os.makedirs(FARMS_DIR, exist_ok=True)
    with open(settings_file(), "w") as f:
        json.dump({"irrigation_value": data.get("irrigation_value"),
                   "irrigation_unit": "m3" if data.get("irrigation_unit") == "m3" else "mm"}, f)
    return jsonify(ok=True)


def ring_area_m2(ring):
    lat0 = sum(c[1] for c in ring) / len(ring)
    kx, ky = 111320 * math.cos(math.radians(lat0)), 110540
    pts = [(c[0] * kx, c[1] * ky) for c in ring]
    a = sum(pts[i][0] * pts[(i + 1) % len(pts)][1] - pts[(i + 1) % len(pts)][0] * pts[i][1] for i in range(len(pts)))
    return abs(a / 2)


def irrigation_mm_week(props, area_m2):
    """Weekly irrigation in mm from what the farmer entered (mm per week, or m3 per week), or None."""
    try:
        v = float(props.get("irrigation_value"))
    except (TypeError, ValueError):
        return None
    if v < 0:
        return None
    return v / area_m2 * 1000 if props.get("irrigation_unit") == "m3" else v


_wx_cache = {}


def get_weather(lat, lon):
    """Daily ET0, rain and max temperature (Open-Meteo model grid), cached for a few hours."""
    key = (round(lat, 2), round(lon, 2))
    hit = _wx_cache.get(key)
    if hit and time.time() - hit[0] < 3 * 3600:
        return hit[1]
    r = requests.get("https://api.open-meteo.com/v1/forecast", timeout=30, params={
        "latitude": lat, "longitude": lon, "timezone": "Asia/Dubai", "past_days": 60, "forecast_days": 1,
        "daily": "et0_fao_evapotranspiration,precipitation_sum,temperature_2m_max"})
    r.raise_for_status()
    d = r.json()["daily"]
    out = {t: {"et0": e, "rain": p, "tmax": m} for t, e, p, m in zip(
        d["time"], d["et0_fao_evapotranspiration"], d["precipitation_sum"], d["temperature_2m_max"])}
    _wx_cache[key] = (time.time(), out)
    return out


# ================= Water stress =================
# Plants: NDMI of the farm, median of the latest 21 days minus median of the 21 days before. A fall of 0.03 or more = drying.
# Water: the canopy method (Al-Muaini et al. 2019, Agric. Water Manage. 223). Canopy cover FGC from the high-resolution photo
# (Sentinel-2 when there is no photo) gives the light the palms intercept, LI = 0.82 x FGC - 0.09, and Kc = 0.95 x LI.
# The palms use ETc = Kc x ET0; the irrigation target is 1.5 x ETc (25% safety margin and 25% to flush salt).
# Answer: drying -> "drying"; plants stable -> "ok"; too few photos -> "unknown". The map shows the pixels that are drying.
MIN_PIXELS = 9
CUR_DAYS, GAP_DAYS = 21, 21
MIN_PASSES = 2                   # each window needs this many clear passes, otherwise "not enough photos"
DROP = 0.03                      # NDMI fall that counts as drying
KC = 0.95                        # date palm crop coefficient
IRRIG_EFF = 0.9                  # share of applied water that reaches the palms
BALANCE_DAYS = 14
DEFICIT_PCT = 15                 # supply this % or more below need = short
EXCESS_PCT = 30                  # supply this % or more above need = more than needed (some surplus is normal: it flushes salt)
RAIN_MIN, RAIN_EFF = 5, 0.8      # daily rain under 5 mm is ignored; above it 80% counts
LI_A, LI_B = 0.82, -0.09         # light intercepted LI = A x FGC + B
KC_FULL = 0.95                   # Kc = KC_FULL x LI
TARGET_FACTOR = 1.5              # irrigation target = 1.5 x ETc
YEAR_ARCHIVE = "https://archive-api.open-meteo.com/v1/archive"


def canopy_kc(fgc):
    li = min(1.0, max(0.0, LI_A * fgc + LI_B))
    return {"fgc": fgc, "li": li, "kc": KC_FULL * li}


def farm_canopy(ring, geometry):
    """FGC for the water method: photo first, Sentinel-2 if the photo cannot be used. Also the palm count for litres per palm."""
    try:
        c = crown_map(ring)
        palms = c["palms"] or c["expected_palms"]
        return {**canopy_kc(c["fgc"]), "source": "photo", "palms": palms, "palms_counted": c["palms"], "palms_expected": c["expected_palms"]}
    except Exception:
        s = s2_fgc(geometry)
        return {**canopy_kc(s["fgc"]), "source": "sentinel-2", "palms": None, "palms_counted": None, "palms_expected": None}


BLOCK_HA = 0.5                   # ha: about one drip valve zone; the farm is split into blocks of about this size,
BLOCKS_MIN, BLOCKS_MAX = 2, 16   # lined up with the planting rows (borders fall between palm rows), as near square as the farm allows
BLOCK_FALLBACK_STEP = 7.5        # m: planting step assumed when no planting grid is found
CHECK_DROP = 0.15                # a block whose canopy cover is this much below its best of the same months in the last CHECK_YEARS
CHECK_YEARS = 3                  # years (each year shifted by the farm-wide change, so a different image does not count) is marked
                                 # "check on the ground" and keeps that earlier cover for its water: drying palms must not get less water


def farm_frame(ring, zoom=CROWN_ZOOM):
    """The crown photo's pixel frame (Web Mercator, about 0.55 m) for an outline, without downloading the photo."""
    n = 2 ** zoom
    def xy(lon, lat):
        return (lon + 180) / 360 * n * 256, (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n * 256
    def lonlat(px, py):
        return px / (n * 256) * 360 - 180, np.degrees(np.arctan(np.sinh(np.pi * (1 - 2 * np.asarray(py, float) / (n * 256)))))
    pts = np.array([xy(c[0], c[1]) for c in ring])
    x0, y0 = np.floor(pts.min(0)).astype(int) - 2
    x1, y1 = np.ceil(pts.max(0)).astype(int) + 2
    W, H = int(x1 - x0), int(y1 - y0)
    poly = Image.new("1", (W, H), 0)
    ImageDraw.Draw(poly).polygon([(float(px - x0), float(py - y0)) for px, py in pts], fill=1)
    mpp = 156543.03392 * math.cos(math.radians(sum(c[1] for c in ring) / len(ring))) / n
    west, north = lonlat(x0, y0)
    east, south = lonlat(x1, y1)
    return {"x0": int(x0), "y0": int(y0), "W": W, "H": H, "inside": np.asarray(poly, bool), "mpp": mpp, "lonlat": lonlat,
            "bounds": [[float(south), float(west)], [float(north), float(east)]]}


def water_blocks(ring, geometry, wx_days, end, year_days=None):
    """The farm as irrigation blocks of about BLOCK_HA each. Each block's water comes from its own canopy cover measured on the high-resolution photo,
    as in Al-Muaini et al. (2019): FGC = crown area share x (1 - light through the fronds) -> LI -> Kc -> 1.5 x ETc.
    Sentinel-2 canopy cover is worked out for each block too, as an alternative that still needs calibration on the ground."""
    f = farm_frame(ring)
    H, W, mpp, inside = f["H"], f["W"], f["mpp"], f["inside"]
    grid, centres, crown = None, np.zeros((0, 2)), None
    try:
        c = crown_map(ring)
        grid = c["grid"]
        centres = _crown_centres.get(json.dumps(ring), centres)
        crown = _crown_masks.get(json.dumps(ring))
    except Exception:
        pass
    # row coordinates: steps along the two planting directions; whole numbers fall between palm rows
    if grid and len(centres):
        a1, a2 = (math.radians(a) for a in grid["dir_deg"])
        s1, s2_ = grid["step_m"]
        e1, e2 = np.array([math.cos(a1), math.sin(a1)]) * s1, np.array([math.cos(a2), math.sin(a2)]) * s2_
        p0 = np.array([centres[0][1] + 0.5, centres[0][0] + 0.5]) * mpp
        origin = p0 - 0.5 * (e1 + e2)
        cell_m2 = grid["cell_m2"]
    else:
        e1, e2 = np.array([BLOCK_FALLBACK_STEP, 0.0]), np.array([0.0, BLOCK_FALLBACK_STEP])
        origin, cell_m2 = np.zeros(2), None
    inv = np.linalg.inv(np.column_stack([e1, e2]))
    xs, ys = (np.arange(W) + 0.5) * mpp - origin[0], (np.arange(H) + 0.5) * mpp - origin[1]
    u = inv[0, 0] * xs[None, :] + inv[0, 1] * ys[:, None]
    v = inv[1, 0] * xs[None, :] + inv[1, 1] * ys[:, None]
    U, V = u[inside], v[inside]
    len_u = (U.max() - U.min()) * np.linalg.norm(e1)
    len_v = (V.max() - V.min()) * np.linalg.norm(e2)
    block = np.full((H, W), -1, int)
    # how many blocks: about one per BLOCK_HA; split each side so the blocks come out near square
    n_want = int(np.clip(round(inside.sum() * mpp * mpp / 10000 / BLOCK_HA), BLOCKS_MIN, BLOCKS_MAX))
    best = None
    for nu in range(1, n_want + 1):
        nv = max(1, round(n_want / nu))
        bu, bv = len_u / nu, len_v / nv
        score = abs(math.log(bu / bv)) + 0.5 * abs(nu * nv - n_want)   # square blocks, close to the count wanted
        if best is None or score < best[0]:
            best = (score, nu, nv)
    _, nu, nv = best
    cuts_u = sorted({round(float(np.quantile(U, i / nu))) for i in range(1, nu)})
    cuts_v = sorted({round(float(np.quantile(V, i / nv))) for i in range(1, nv)})
    block[inside] = np.searchsorted(cuts_u, U, side="right") * (len(cuts_v) + 1) + np.searchsorted(cuts_v, V, side="right")
    layout = "strips" if min(nu, nv) == 1 else f"{nu}x{nv}"
    _, ids = np.unique(block[inside], return_inverse=True)
    block[inside] = ids
    nb = int(ids.max()) + 1
    n_px = np.bincount(block[inside], minlength=nb)

    # canopy cover from the photo (the paper's method)
    if crown is not None:
        crown_px = np.bincount(block[inside], weights=crown[inside].astype(float), minlength=nb)
        fgc_photo = crown_px / n_px * (1 - FROND_GAP)
    else:
        crown_px, fgc_photo = None, None

    # canopy cover from Sentinel-2 (alternative; the NDVI -> FGC line is provisional until calibrated on the ground)
    s2 = s2_fgc(geometry)
    (s_s, s_w), (s_n, s_e) = s2["bounds"]
    vals = np.array(s2["fgc_grid"]["values"], float)
    rows, cols = vals.shape
    lon = f["lonlat"](f["x0"] + np.arange(W) + 0.5, 0)[0]
    lat = f["lonlat"](0, f["y0"] + np.arange(H) + 0.5)[1]
    ci = np.clip(np.floor((lon - s_w) / (s_e - s_w) * cols).astype(int), 0, cols - 1)
    ri = np.clip(np.floor((s_n - lat) / (s_n - s_s) * rows).astype(int), 0, rows - 1)
    fpix = vals[np.ix_(ri, ci)] / 100
    good = inside & (fpix >= 0)
    farm_s2 = float(fpix[good].mean()) if good.any() else s2["fgc"]
    n_good = np.bincount(block[good], minlength=nb)
    now_k = [float(v_) if n else farm_s2 for v_, n in zip(np.bincount(block[good], weights=fpix[good], minlength=nb) / np.maximum(n_good, 1), n_good)]
    # change check: canopy now against the best of the same months in the last CHECK_YEARS years (each shifted by the farm-wide change)
    base_k, shifts, earlier = [None] * nb, [], []
    for yrs in range(1, CHECK_YEARS + 1):
        try:
            prev = s2_fgc(geometry, date.fromisoformat(s2["date_to"]) - timedelta(days=365 * yrs))
        except Exception:
            continue
        pv = np.array(prev["fgc_grid"]["values"], float)
        ppix = pv[np.ix_(np.clip(ri, 0, pv.shape[0] - 1), np.clip(ci, 0, pv.shape[1] - 1))] / 100
        pgood = inside & (ppix >= 0)
        n_prev = np.bincount(block[pgood], minlength=nb)
        sum_prev = np.bincount(block[pgood], weights=ppix[pgood], minlength=nb)
        then = [float(sum_prev[k] / n_prev[k]) if n_prev[k] else None for k in range(nb)]
        d = [t - n_ for t, n_ in zip(then, now_k) if t is not None]
        shift = float(np.median(d)) if d else 0.0
        shifts.append(shift)
        earlier.append([prev["date_from"], prev["date_to"]])
        for k in range(nb):
            if then[k] is not None:
                base_k[k] = then[k] - shift if base_k[k] is None else max(base_k[k], then[k] - shift)

    yy, xx = np.nonzero(inside)
    cy = np.bincount(block[inside], weights=yy + 0.5, minlength=nb) / n_px
    cx = np.bincount(block[inside], weights=xx + 0.5, minlength=nb) / n_px
    counted = np.zeros(nb, int)
    if len(centres):
        r_, c_ = np.clip(np.round(centres[:, 0]).astype(int), 0, H - 1), np.clip(np.round(centres[:, 1]).astype(int), 0, W - 1)
        ok = block[r_, c_] >= 0
        counted = np.bincount(block[r_[ok], c_[ok]], minlength=nb)

    wk = weekly_target(wx_days, end, canopy_kc(farm_s2))
    et0_w, rain_w = wk["et0_week_mm"], wk["rain_week_mm"]
    def rain_eff(r):
        return RAIN_EFF * r if r >= RAIN_MIN else 0.0
    def water(fgc, area, palms):
        cm = canopy_kc(fgc)
        mm_w = TARGET_FACTOR * max(0.0, cm["kc"] * et0_w - rain_w)
        m3_w = mm_w * area / 1000
        out = {"fgc": fgc, "li": cm["li"], "kc": cm["kc"], "target_week_mm": mm_w, "m3_week": m3_w,
               "litres_palm_day": m3_w * 1000 / 7 / palms if palms else None}
        if year_days:
            out["year_m3"] = sum(TARGET_FACTOR * max(0.0, cm["kc"] * d["et0"] - rain_eff(d["rain"])) for d in year_days) * area / 1000
        return out
    source = "photo" if fgc_photo is not None else "sentinel-2"
    total_px = float(n_px.sum())
    expected = c["expected_palms"] if grid and c.get("expected_palms") else None
    blocks = []
    for k in range(nb):
        area = float(n_px[k]) * mpp * mpp
        # the palms we counted in this block: the farmer can check them as dots on the map
        # where crowns touch they are counted as one, so a block holds at least its crown area / the space each palm has
        by_area = crown_px[k] * mpp * mpp / cell_m2 if (cell_m2 and crown_px is not None) else 0
        palms = int(round(max(counted[k], by_area))) or (expected * n_px[k] / total_px if expected else None)
        main = water(float(fgc_photo[k]) if fgc_photo is not None else now_k[k], area, palms)
        alt = water(now_k[k], area, palms)
        lon_c, lat_c = f["lonlat"](f["x0"] + cx[k], f["y0"] + cy[k])
        check = base_k[k] is not None and base_k[k] - now_k[k] > CHECK_DROP
        blocks.append({"id": k, "name": f"Block {k + 1}", "lat": float(lat_c), "lon": float(lon_c), "area_m2": area,
                       "palms": palms, "palms_counted": int(counted[k]), **main, "s2": alt,
                       "fgc_s2_before": base_k[k], "check": bool(check)})

    # picture: blocks shaded light to dark blue by the water they need, white borders, orange border where to check
    key = "litres_palm_day" if all(b["litres_palm_day"] for b in blocks) else "target_week_mm"
    vals_b = np.array([b[key] for b in blocks])
    lo, hi = float(vals_b.min()), float(vals_b.max())
    t = (vals_b - lo) / (hi - lo) if hi > lo else np.full(nb, 0.5)
    c0, c1 = np.array([222, 235, 247]), np.array([8, 81, 156])
    colours = (c0[None, :] + (c1 - c0)[None, :] * t[:, None]).astype(np.uint8)
    rgba = np.zeros((H, W, 4), np.uint8)
    rgba[inside, :3] = colours[block[inside]]
    rgba[inside, 3] = 130
    edge = np.zeros((H, W), bool)
    edge[:, :-1] |= block[:, :-1] != block[:, 1:]
    edge[:-1, :] |= block[:-1, :] != block[1:, :]
    edge = ndimage.binary_dilation(edge, iterations=2) & inside
    rgba[edge] = (255, 255, 255, 240)
    flagged = np.isin(block, [b["id"] for b in blocks if b["check"]])
    rgba[flagged & ~ndimage.binary_erosion(flagged, iterations=4)] = (255, 140, 0, 255)
    step = max(1, int(round(3 / mpp)))
    gid = block[step // 2::step, step // 2::step]
    total_area = float(inside.sum()) * mpp * mpp
    return {"image": png_uri(rgba), "bounds": f["bounds"], "blocks": blocks, "value": key, "min": lo, "max": hi,
            "block_grid": {"values": gid.tolist(), "rows": int(gid.shape[0]), "cols": int(gid.shape[1]), "step_px": step, "height_px": H, "width_px": W},
            "aligned": bool(grid and len(centres)), "layout": layout, "n_blocks": nb, "area_m2": total_area, "week": wk, "source": source,
            "s2_dates": [s2["date_from"], s2["date_to"]], "s2_date": s2["date"], "s2_fit": s2["fit"], "earlier_dates": earlier,
            "check_drop": CHECK_DROP, "check_years": CHECK_YEARS, "farm_shifts": shifts, "n_check": sum(b["check"] for b in blocks)}


def weekly_target(wx_days, end, canopy):
    """This week's irrigation target from the last BALANCE_DAYS of weather (ET0 and rain that counts)."""
    days = [(end - timedelta(days=i)).isoformat() for i in range(BALANCE_DAYS)]
    rows = [wx_days[d] for d in days if d in wx_days and wx_days[d]["et0"] is not None]
    if len(rows) < 0.7 * BALANCE_DAYS:
        raise ValueError("weather data is missing for these dates")
    et0_day = sum(r["et0"] for r in rows) / len(rows)
    rain_day = sum(RAIN_EFF * (r["rain"] or 0) for r in rows if (r["rain"] or 0) >= RAIN_MIN) / len(rows)
    etc_day = canopy["kc"] * et0_day
    target_day = TARGET_FACTOR * max(0.0, etc_day - rain_day)
    return {"days": BALANCE_DAYS, "et0_per_day": et0_day, "et0_week_mm": et0_day * 7, "rain_week_mm": rain_day * 7,
            "etc_week_mm": etc_day * 7, "target_week_mm": target_day * 7, "fao_week_mm": max(0.0, KC * et0_day - rain_day) * 7 / IRRIG_EFF,
            **canopy}


def year_weather(lat, lon, year):
    """Daily ET0 and rain for one calendar year (Open-Meteo historical weather, ERA5), saved on disk."""
    path = os.path.join(CACHE_DIR, f"wx_{year}_{lat:.2f}_{lon:.2f}.json")
    if os.path.exists(path):
        with open(path) as f:
            return json.load(f)
    r = requests.get(YEAR_ARCHIVE, timeout=60, params={
        "latitude": round(lat, 3), "longitude": round(lon, 3), "start_date": f"{year}-01-01", "end_date": f"{year}-12-31",
        "timezone": "Asia/Dubai", "daily": "et0_fao_evapotranspiration,precipitation_sum"})
    r.raise_for_status()
    d = r.json()["daily"]
    out = [{"date": t, "et0": e or 0.0, "rain": p or 0.0} for t, e, p in zip(d["time"], d["et0_fao_evapotranspiration"], d["precipitation_sum"])]
    with open(path, "w") as f:
        json.dump(out, f)
    return out

# Statistical API: farm mean NDMI and NDVI per day, clouds/shadow/snow (SCL 3, 8, 9, 10, 11) and non-vegetated pixels excluded.
STATS_EVALSCRIPT = """//VERSION=3
function setup() {
  return {
    input: [{ bands: ["B04", "B08", "B11", "SCL", "dataMask"] }],
    output: [{ id: "ndmi", bands: 1, sampleType: "FLOAT32" },
             { id: "ndvi", bands: 1, sampleType: "FLOAT32" },
             { id: "dataMask", bands: 1 }]
  };
}
function evaluatePixel(s) {
  const bad = [3, 8, 9, 10, 11].indexOf(s.SCL) >= 0;
  const ndvi = (s.B08 - s.B04) / (s.B08 + s.B04);
  const ndmi = (s.B08 - s.B11) / (s.B08 + s.B11);
  const ok = s.dataMask === 1 && !bad && isFinite(ndvi) && isFinite(ndmi) && ndvi >= __VEG__;
  return { ndmi: [ndmi], ndvi: [ndvi], dataMask: [ok ? 1 : 0] };
}
""".replace("__VEG__", str(VEG_MIN))

# Process API: one image per period with [NDMI, NDVI, valid]
CHANGE_EVALSCRIPT = """//VERSION=3
function setup() {
  return { input: ["B04", "B08", "B11", "SCL", "dataMask"], output: { bands: 3, sampleType: "FLOAT32" } };
}
function evaluatePixel(s) {
  const bad = [3, 8, 9, 10, 11].indexOf(s.SCL) >= 0;
  const ndvi = (s.B08 - s.B04) / (s.B08 + s.B04);
  const ndmi = (s.B08 - s.B11) / (s.B08 + s.B11);
  const ok = s.dataMask === 1 && !bad && isFinite(ndvi) && isFinite(ndmi);
  return [ok ? ndmi : 0, ok ? ndvi : 0, ok ? 1 : 0];
}
"""


def farm_setup():
    """Boundary geometry plus the image size used by the Process API (about 10 m per pixel)."""
    features = read_boundary().get("features", [])
    if not features:
        return None
    geometry = features[0]["geometry"]
    coords = geometry["coordinates"][0]
    lons, lats = [c[0] for c in coords], [c[1] for c in coords]
    west, east, south, north = min(lons), max(lons), min(lats), max(lats)
    mid_lat = (north + south) / 2
    width_m = (east - west) * 111320 * math.cos(math.radians(mid_lat))
    height_m = (north - south) * 110540
    scale = min(1.0, 2500 / max(width_m / 10, height_m / 10, 1))
    return {
        "geometry": geometry, "bbox": [west, south, east, north], "mid_lat": mid_lat,
        "width_m": width_m, "height_m": height_m,
        "width": max(1, int(width_m / 10 * scale)), "height": max(1, int(height_m / 10 * scale)),
    }


def end_date():
    try:
        return date.fromisoformat(request.args.get("to", ""))
    except ValueError:
        return date.today()


def end_date():
    try:
        return date.fromisoformat(request.args.get("to", ""))
    except ValueError:
        return date.today()


def parse_stats(raw):
    points = []
    for item in raw.get("data", []):
        try:
            nd = item["outputs"]["ndmi"]["bands"]["B0"]["stats"]
            nv = item["outputs"]["ndvi"]["bands"]["B0"]["stats"]
        except KeyError:
            continue
        n = nd.get("sampleCount", 0) - nd.get("noDataCount", 0)
        m, v = nd.get("mean"), nv.get("mean")
        if n < MIN_PIXELS or not all(isinstance(x, (int, float)) and not math.isnan(x) for x in (m, v)):
            continue
        points.append({"date": item["interval"]["from"][:10], "ndmi": round(m, 4), "ndvi": round(v, 4), "pixels": int(n)})
    if points:   # drop partly cloudy passes: far fewer clear pixels than the best pass would bias the farm mean
        nmax = max(p["pixels"] for p in points)
        points = [p for p in points if p["pixels"] >= 0.5 * nmax]
    return points


def load_triple(content):
    arr = tifffile.imread(io.BytesIO(content)).astype("float32")
    if arr.ndim == 3 and arr.shape[0] == 3 and arr.shape[2] != 3:
        arr = np.moveaxis(arr, 0, -1)
    if arr.ndim != 3 or arr.shape[2] < 3:
        raise ValueError("Unexpected image format from Sentinel Hub.")
    return arr


def window_stats(points, a, b):
    v = sorted(p["ndmi"] for p in points if a <= p["date"] <= b)
    return (float(np.median(v)) if v else None), len(v)


def plant_response(geometry, mid_lat, end, force):
    """Latest 21 days vs the 21 days before (medians of clear passes)."""
    cur_from, prev_to = end - timedelta(days=CUR_DAYS - 1), end - timedelta(days=GAP_DAYS)
    prev_from = prev_to - timedelta(days=CUR_DAYS - 1)
    payload = {
        "input": {"bounds": {"geometry": geometry, "properties": {"crs": "http://www.opengis.net/def/crs/EPSG/0/4326"}},
                  "data": [{"type": "sentinel-2-l2a", "dataFilter": {"maxCloudCoverage": 80}}]},
        "aggregation": {"timeRange": {"from": f"{prev_from}T00:00:00Z", "to": f"{end + timedelta(days=1)}T00:00:00Z"},
                        "aggregationInterval": {"of": "P1D"}, "evalscript": STATS_EVALSCRIPT,
                        "resx": 10 / (111320 * math.cos(math.radians(mid_lat))), "resy": 10 / 110540},
        "calculations": {"default": {}},
    }
    content, _ = fetch_cached(payload, "json", force, url=PROVIDER["stats"])
    points = sorted(parse_stats(json.loads(content)), key=lambda p: p["date"])
    cur, n_cur = window_stats(points, cur_from.isoformat(), end.isoformat())
    prev, n_prev = window_stats(points, prev_from.isoformat(), prev_to.isoformat())
    enough = n_cur >= MIN_PASSES and n_prev >= MIN_PASSES
    change = (cur - prev) if enough else None
    return {"current": cur, "previous": prev, "change": change, "n_current": n_cur, "n_previous": n_prev,
            "enough": enough, "min_passes": MIN_PASSES, "threshold": -DROP,
            "declining": (change <= -DROP) if change is not None else None,
            "windows": {"current_from": str(cur_from), "current_to": str(end), "previous_from": str(prev_from), "previous_to": str(prev_to)}}


def water_balance(wx_days, end, irr_week_mm):
    """Need vs supply over BALANCE_DAYS. Returns None when the farmer has not entered irrigation."""
    days = [(end - timedelta(days=i)).isoformat() for i in range(BALANCE_DAYS)]
    rows = [wx_days[d] for d in days if d in wx_days and wx_days[d]["et0"] is not None]
    if len(rows) < 0.7 * BALANCE_DAYS:
        raise ValueError("weather data is missing for these dates")
    et0 = sum(r["et0"] for r in rows) / len(rows) * BALANCE_DAYS
    rain = sum(RAIN_EFF * (r["rain"] or 0) for r in rows if (r["rain"] or 0) >= RAIN_MIN)
    need = KC * et0
    out = {"days": BALANCE_DAYS, "et0_mm": et0, "kc": KC, "need_mm": need, "rain_counted_mm": rain, "irrigation_entered": irr_week_mm is not None}
    if irr_week_mm is None:
        return out
    given = irr_week_mm * BALANCE_DAYS / 7 * IRRIG_EFF
    deficit = need - rain - given
    pct = 100 * deficit / need if need > 0 else 0
    short_week = max(0.0, deficit) / BALANCE_DAYS * 7
    out.update(irrigation_week_mm=irr_week_mm, irrigation_applied_mm=irr_week_mm * BALANCE_DAYS / 7, efficiency=IRRIG_EFF,
               given_mm=given, deficit_mm=deficit, deficit_pct=pct, short=pct >= DEFICIT_PCT,
               add_mm_week=max(5, int(round(short_week / 5.0)) * 5))
    surplus = -deficit                                  # supply minus need (negative deficit)
    excess_pct = 100 * surplus / need if need > 0 else 0
    cut_week = max(0.0, surplus) / BALANCE_DAYS * 7 / IRRIG_EFF    # applied water to remove (only IRRIG_EFF of it reaches the palms)
    out.update(surplus_mm=surplus, excess_pct=excess_pct, excess=excess_pct >= EXCESS_PCT,
               cut_mm_week=min(irr_week_mm, max(5, int(round(cut_week / 5.0)) * 5)))
    return out


def drying_map(recent_content, prev_content, farm):
    """Only the pixels whose NDMI fell by DROP or more (smoothed into patches); everything else is left clear."""
    R, P = load_triple(recent_content), load_triple(prev_content)
    if R.shape != P.shape:
        raise ValueError("The two periods came back with different sizes. Try again.")
    ok = (R[..., 2] > 0.5) & (P[..., 2] > 0.5) & (R[..., 1] >= VEG_MIN) & (P[..., 1] >= VEG_MIN)
    n = int(ok.sum())
    if n < MIN_PIXELS:
        raise ValueError("Not enough clear satellite pixels over your palms in both periods.")
    delta = R[..., 0] - P[..., 0]
    wb = ndimage.gaussian_filter(ok.astype("float32"), 1.0)
    sm = ndimage.gaussian_filter(np.where(ok, delta, 0).astype("float32"), 1.0) / np.maximum(wb, 1e-6)
    shown = ndimage.binary_closing(ok, structure=np.ones((3, 3), bool), iterations=1) & (wb > 0.3)
    H, W = ok.shape
    up = max(1, min(4, 2000 // max(H, W)))
    sm_u = ndimage.zoom(sm, up, order=1)
    shown_u = ndimage.zoom(shown.astype(np.uint8), up, order=0).astype(bool)
    dry = shown_u & (sm_u <= -DROP)
    cell_ha = (farm["width_m"] / (W * up)) * (farm["height_m"] / (H * up)) / 10000
    rgba = np.zeros((H * up, W * up, 4), np.uint8)
    rgba[dry] = (140, 81, 10, 205)
    buf = io.BytesIO()
    Image.fromarray(rgba, "RGBA").save(buf, "PNG")
    total = max(int(shown_u.sum()), 1)
    return {"image": "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode(),
            "drying_ha": int(dry.sum()) * cell_ha, "drying_pct": 100 * int(dry.sum()) / total, "pixels": n}


ANSWERS = {
    "ok": ("Water looks enough", "#2E7D4F", "Plants look stable and your farm gets about what the palms use.", "Keep your current irrigation."),
    "short": ("Water may be short", "#F5B63B", "Plants look fine so far, but your farm gets less water than the palms are likely using.",
              "Add about {mm} mm per week ({m3} m³ per hectare), or check that every line delivers what you planned."),
    "excess": ("Water may be more than needed", "#3B82C4", "Plants look stable, but your farm gets more water than the palms are likely using, based on the water you entered.",
               "You could reduce by about {mm} mm per week ({m3} m³ per hectare). Keep a little extra if you flush salt from the soil."),
    "drying": ("Palms are drying", "#B3261E", "The plants are drying compared with the 3 weeks before. The brown areas on the map show where.", ""),
    "unknown": ("We need more information", "#8A948D", "", ""),
}


@app.get("/api/waterstress")
def waterstress():
    farm = farm_setup()
    if not farm:
        return jsonify(error="Draw your farm boundary first."), 400
    end, force = end_date(), bool(request.args.get("refresh"))
    ring = farm["geometry"]["coordinates"][0]
    lat, lon = sum(c[1] for c in ring) / len(ring), sum(c[0] for c in ring) / len(ring)
    area_m2 = ring_area_m2(ring)

    plants, plants_error, water, water_error = None, None, None, None
    try:
        plants = plant_response(farm["geometry"], farm["mid_lat"], end, force)
    except Exception as e:
        plants_error = str(e)
    try:
        wb = water_blocks(ring, farm["geometry"], get_weather(lat, lon), end)
        bl, area_b = wb["blocks"], wb["area_m2"]
        wavg = lambda k: sum(b[k] * b["area_m2"] for b in bl) / area_b
        m3 = sum(b["m3_week"] for b in bl)
        m3_s2 = sum(b["s2"]["m3_week"] for b in bl)
        palms = sum(b["palms"] for b in bl) if all(b["palms"] for b in bl) else None
        water = {**wb["week"], "fgc": wavg("fgc"), "li": wavg("li"), "kc": wavg("kc"), "source": wb["source"],
                 "target_m3_week": m3, "target_week_mm": m3 / area_b * 1000, "palms": round(palms) if palms else None,
                 "litres_palm_day": m3 * 1000 / 7 / palms if palms else None, "blocks": wb,
                 "s2_m3_week": m3_s2, "s2_litres_palm_day": m3_s2 * 1000 / 7 / palms if palms else None,
                 "s2_fgc": sum(b["s2"]["fgc"] * b["area_m2"] for b in bl) / area_b}
        water["etc_week_mm"] = water["kc"] * water["et0_week_mm"]
    except Exception as e:
        water_error = f"Could not work out the water target: {e}"

    declining = plants["declining"] if plants else None
    state = "drying" if declining else "unknown" if declining is None else "ok"
    title, color, explain, action = WATER_ANSWERS[state]
    if water:
        give = f"This week give about {water['target_week_mm']:.0f} mm ({water['target_m3_week']:.0f} m³ for your farm" + \
               (f", about {water['litres_palm_day']:.0f} litres per palm a day)." if water.get("litres_palm_day") else ").")
        action = give if state != "drying" else action + " " + give

    map_, map_error = None, None
    if declining:
        cur_from = end - timedelta(days=CUR_DAYS - 1)
        prev_to = end - timedelta(days=GAP_DAYS)
        prev_from = prev_to - timedelta(days=CUR_DAYS - 1)

        def payload_for(a, b):
            return {"input": {"bounds": {"bbox": farm["bbox"], "geometry": farm["geometry"],
                                         "properties": {"crs": "http://www.opengis.net/def/crs/EPSG/0/4326"}},
                              "data": [{"type": "sentinel-2-l2a", "dataFilter": {
                                  "timeRange": {"from": f"{a}T00:00:00Z", "to": f"{b}T23:59:59Z"},
                                  "maxCloudCoverage": 30, "mosaickingOrder": "leastCC"}}]},
                    "output": {"width": farm["width"], "height": farm["height"],
                               "responses": [{"identifier": "default", "format": {"type": "image/tiff"}}]},
                    "evalscript": CHANGE_EVALSCRIPT}
        try:
            recent, _ = fetch_cached(payload_for(cur_from, end), "tif", force)
            prev, _ = fetch_cached(payload_for(prev_from, prev_to), "tif", force)
            map_ = drying_map(recent, prev, farm)
        except Exception as e:
            map_error = str(e)

    return jsonify(state=state, title=title, color=color, explanation=explain, action=action, area_ha=area_m2 / 10000,
                   plants=plants, plants_error=plants_error, water=water, water_error=water_error,
                   map=map_, map_error=map_error, as_of=str(end),
                   settings={"drop": DROP, "li_a": LI_A, "li_b": LI_B, "kc_full": KC_FULL, "target_factor": TARGET_FACTOR,
                             "balance_days": BALANCE_DAYS, "rain_min": RAIN_MIN, "rain_eff": RAIN_EFF,
                             "current_days": CUR_DAYS, "gap_days": GAP_DAYS, "min_passes": MIN_PASSES, "veg_min": VEG_MIN})


WATER_ANSWERS = {
    "ok": ("Palms look stable", "#2E7D4F", "The leaves hold as much water as in the 3 weeks before.", ""),
    "drying": ("Palms are drying", "#B3261E", "The plants are drying compared with the 3 weeks before. The brown areas on the map show where.",
               "Walk the brown areas this week: check emitters and valves, uneven delivery, salty or waterlogged soil, pests such as red palm weevil, and recent pruning."),
    "unknown": ("We need more photos", "#8A948D", "There are not enough clear satellite photos of your farm in the last weeks to see how the plants are doing.", ""),
}


@app.get("/api/water-year")
def water_year():
    """Irrigation month by month over the last full year, by four methods, and the saving of the canopy method."""
    features = read_boundary().get("features", [])
    if not features:
        return jsonify(error="Draw your farm boundary first."), 400
    geometry = features[0]["geometry"]
    ring = geometry["coordinates"][0]
    lat, lon = sum(c[1] for c in ring) / len(ring), sum(c[0] for c in ring) / len(ring)
    area_m2 = ring_area_m2(ring)
    year = date.today().year - 1
    try:
        days = year_weather(lat, lon, year)
    except Exception as e:
        return jsonify(error=f"Could not get the weather for {year}: {e}"), 502
    photo, s2, photo_err, s2_err, palms = None, None, None, None, None
    try:
        c = crown_map(ring)
        photo = canopy_kc(c["fgc"])
        palms = {"counted": c["palms"], "expected": c["expected_palms"]}
    except Exception as e:
        photo_err = str(e)
    if palms:
        try:   # the same palm numbers as the irrigation blocks (touching crowns counted by area)
            wb = water_blocks(ring, geometry, get_weather(lat, lon), end_date())
            if all(b["palms"] for b in wb["blocks"]):
                palms["estimated"] = int(round(sum(b["palms"] for b in wb["blocks"])))
        except Exception:
            pass
    try:
        s2 = canopy_kc(s2_fgc(geometry)["fgc"])
    except Exception as e:
        s2_err = str(e)

    def rain_eff(r):
        return RAIN_EFF * r if r >= RAIN_MIN else 0.0
    fao = [max(0.0, KC * d["et0"] - rain_eff(d["rain"])) / IRRIG_EFF for d in days]
    weeks = [sum(fao[i:i + 7]) for i in range(0, len(fao) - 6, 7)]
    fixed_day = max(weeks) / 7                                   # one setting all year, sized for the hottest week
    methods = {"fixed": [fixed_day] * len(days), "fao": fao}
    for name, cm in (("photo", photo), ("s2", s2)):
        if cm:
            methods[name] = [TARGET_FACTOR * max(0.0, cm["kc"] * d["et0"] - rain_eff(d["rain"])) for d in days]
    months = []
    for m in range(1, 13):
        idx = [i for i, d in enumerate(days) if int(d["date"][5:7]) == m]
        months.append({"month": m, "days": len(idx), "et0_mm": sum(days[i]["et0"] for i in idx),
                       "mm": {k: sum(v[i] for i in idx) for k, v in methods.items()}})
    totals = {k: sum(v) for k, v in methods.items()}
    best = "photo" if "photo" in totals else "s2" if "s2" in totals else None
    saving = None
    if best:
        mm = totals["fixed"] - totals[best]
        saving = {"method": best, "mm": mm, "m3": mm * area_m2 / 1000, "pct": 100 * mm / totals["fixed"] if totals["fixed"] else 0,
                  "vs_fao_m3": (totals["fao"] - totals[best]) * area_m2 / 1000}
    return jsonify(year=year, area_ha=area_m2 / 10000, area_m2=area_m2, months=months, totals_mm=totals, saving=saving,
                   canopy={"photo": photo, "s2": s2, "photo_error": photo_err, "s2_error": s2_err}, palms=palms,
                   settings={"kc_fao": KC, "irrigation_efficiency": IRRIG_EFF, "kc_full": KC_FULL, "li_a": LI_A, "li_b": LI_B,
                             "target_factor": TARGET_FACTOR, "rain_min": RAIN_MIN, "rain_eff": RAIN_EFF},
                   source="Open-Meteo historical weather (ERA5)")


if __name__ == "__main__":
    # Debug mode is only safe when nobody else can reach the app.
    # Online it runs under gunicorn instead (see render.yaml): gunicorn server:app
    app.run(debug=not APP_PASSWORD, port=int(os.environ.get("PORT", 5000)))
