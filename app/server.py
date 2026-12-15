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
import time
from datetime import date, timedelta

import numpy as np
import requests
import tifffile
from dotenv import load_dotenv
from PIL import Image
from scipy import ndimage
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


def read_boundary():
    if not os.path.exists(BOUNDARY_FILE):
        return {"type": "FeatureCollection", "features": []}
    with open(BOUNDARY_FILE) as f:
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
    old = read_boundary()
    if old.get("features") and old != new:      # keep one backup, so an example or a redraw never loses a saved farm
        with open(os.path.join(HERE, "farm.previous.geojson"), "w") as f:
            json.dump(old, f)
    with open(BOUNDARY_FILE, "w") as f:
        json.dump(new, f)
    return jsonify(ok=True)


@app.get("/api/indices")
def list_indices():
    return jsonify([
        {"key": k, "label": v["label"], "desc": v["desc"], "ramp": v["ramp"],
         "min": v["min"], "max": v["max"]}
        for k, v in INDICES.items()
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


def zone_evalscript(idx):
    return (ZONE_EVALSCRIPT
            .replace("__BANDS__", json.dumps(idx["bands"] + ["SCL", "dataMask"]))
            .replace("__FORMULA__", idx["formula"]))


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


def classify_zones(content, idx, method, width_m, height_m):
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
        rgba[mask] = (*z["color"], 205)
        stats.append({
            "zone": z["zone"], "label": z["label"], "action": z["action"],
            "color": "#%02x%02x%02x" % z["color"],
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
        "evalscript": zone_evalscript(idx),
    }

    try:
        content, cache_state = fetch_cached(payload, "tif", bool(request.args.get("refresh")))
        result = classify_zones(content, idx, method, width_m, height_m)
    except ValueError as e:
        return jsonify(error=str(e)), 422
    except Exception as e:
        return jsonify(error=str(e)), 502
    result.update(index={"key": key, "label": idx["label"]}, method=method, cache=cache_state)
    return jsonify(result)


# ---------------- Early water stress: NDMI trend and change map ----------------
VEG_MIN = 0.2                  # count only vegetated pixels (NDVI >= this); bare sand and buildings are left out
TREND_DAYS = 90                # length of the NDMI time series
WINDOW_DAYS = 15               # "recent" and "previous" periods compared by the change map
DRY_DROP = 0.05                # a pixel is "drying" if NDMI fell by more than this
WATCH_PCT, ALERT_PCT = 15, 30  # share of vegetated area drying -> Watch / Alert
MIN_PIXELS = 9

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


def windows(end):
    """(previous_from, previous_to, recent_from, recent_to): two back-to-back periods ending at `end`."""
    recent_from = end - timedelta(days=WINDOW_DAYS - 1)
    prev_to = recent_from - timedelta(days=1)
    prev_from = prev_to - timedelta(days=WINDOW_DAYS - 1)
    return prev_from, prev_to, recent_from, end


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


@app.get("/api/timeseries")
def timeseries():
    farm = farm_setup()
    if not farm:
        return jsonify(error="Draw your farm boundary first."), 400
    end = end_date()
    start = end - timedelta(days=TREND_DAYS)
    payload = {
        "input": {
            "bounds": {"geometry": farm["geometry"], "properties": {"crs": "http://www.opengis.net/def/crs/EPSG/0/4326"}},
            "data": [{"type": "sentinel-2-l2a", "dataFilter": {"maxCloudCoverage": 80}}],
        },
        "aggregation": {
            "timeRange": {"from": f"{start}T00:00:00Z", "to": f"{end + timedelta(days=1)}T00:00:00Z"},
            "aggregationInterval": {"of": "P1D"},
            "evalscript": STATS_EVALSCRIPT,
            "resx": 10 / (111320 * math.cos(math.radians(farm["mid_lat"]))),
            "resy": 10 / 110540,
        },
        "calculations": {"default": {}},
    }
    try:
        content, cache_state = fetch_cached(payload, "json", bool(request.args.get("refresh")), url=PROVIDER["stats"])
        points = parse_stats(json.loads(content))
    except Exception as e:
        return jsonify(error=str(e)), 502
    if not points:
        return jsonify(error=f"No clear Sentinel-2 passes over vegetation in the last {TREND_DAYS} days."), 422

    prev_from, prev_to, recent_from, recent_to = windows(end)

    def mean_in(a, b):
        v = [p["ndmi"] for p in points if a.isoformat() <= p["date"] <= b.isoformat()]
        return (sum(v) / len(v), len(v)) if v else (None, 0)

    recent, n_recent = mean_in(recent_from, recent_to)
    prev, n_prev = mean_in(prev_from, prev_to)
    return jsonify(
        points=points,
        summary={
            "latest": points[-1]["ndmi"], "latest_date": points[-1]["date"],
            "recent_mean": recent, "prev_mean": prev, "n_recent": n_recent, "n_prev": n_prev,
            "change": (recent - prev) if recent is not None and prev is not None else None,
        },
        windows={"prev_from": str(prev_from), "prev_to": str(prev_to),
                 "recent_from": str(recent_from), "recent_to": str(recent_to)},
        veg_min=VEG_MIN, cache=cache_state,
    )


def load_triple(content):
    arr = tifffile.imread(io.BytesIO(content)).astype("float32")
    if arr.ndim == 3 and arr.shape[0] == 3 and arr.shape[2] != 3:
        arr = np.moveaxis(arr, 0, -1)
    if arr.ndim != 3 or arr.shape[2] < 3:
        raise ValueError("Unexpected image format from Sentinel Hub.")
    return arr


def change_map(recent_content, prev_content, farm):
    R, P = load_triple(recent_content), load_triple(prev_content)
    if R.shape != P.shape:
        raise ValueError("The two periods came back with different sizes. Try again.")
    ok = ((R[..., 2] > 0.5) & (P[..., 2] > 0.5)
          & (R[..., 1] >= VEG_MIN) & (P[..., 1] >= VEG_MIN))
    n = int(ok.sum())
    if n < MIN_PIXELS:
        raise ValueError("Not enough clear vegetated pixels in both periods. Try a different end date.")

    delta = R[..., 0] - P[..., 0]
    drying = ok & (delta < -DRY_DROP)
    pct = 100 * int(drying.sum()) / n
    H, W = ok.shape
    cell_ha = (farm["width_m"] / W) * (farm["height_m"] / H) / 10000

    # Diverging colours: red = drier, white = unchanged, blue = wetter (full scale +/- 0.15 NDMI)
    f = np.clip((delta + 0.15) / 0.30, 0, 1)[..., None]
    lo, mid, hi = np.array([215, 48, 39]), np.array([255, 255, 255]), np.array([49, 130, 189])
    rgb = np.where(f < 0.5, lo + (mid - lo) * (f / 0.5), mid + (hi - mid) * ((f - 0.5) / 0.5))
    rgba = np.zeros((H, W, 4), np.uint8)
    rgba[..., :3] = rgb.astype(np.uint8)
    rgba[..., 3] = np.where(ok, 205, 0)
    buf = io.BytesIO()
    Image.fromarray(rgba, "RGBA").save(buf, "PNG")

    # Farmer view: only the drying areas, in red (small gaps closed so patches look whole)
    shape = np.ones((3, 3), bool)
    show = ndimage.binary_closing(drying, structure=shape, iterations=1) & ok
    frgba = np.zeros((H, W, 4), np.uint8)
    frgba[show] = (214, 69, 51, 190)
    fbuf = io.BytesIO()
    Image.fromarray(frgba, "RGBA").save(fbuf, "PNG")

    status = "Alert" if pct >= ALERT_PCT else "Watch" if pct >= WATCH_PCT else "OK"
    return {
        "image": "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode(),
        "farmer_image": "data:image/png;base64," + base64.b64encode(fbuf.getvalue()).decode(),
        "status": status,
        "pct_drying": pct,
        "drying_ha": int(drying.sum()) * cell_ha,
        "vegetated_ha": n * cell_ha,
        "mean_change": float(delta[ok].mean()),
        "mean_recent": float(R[..., 0][ok].mean()),
        "mean_prev": float(P[..., 0][ok].mean()),
        "pixels": n,
        "thresholds": {"dry_drop": DRY_DROP, "watch_pct": WATCH_PCT, "alert_pct": ALERT_PCT, "veg_min": VEG_MIN},
    }


@app.get("/api/change")
def change():
    farm = farm_setup()
    if not farm:
        return jsonify(error="Draw your farm boundary first."), 400
    end = end_date()
    prev_from, prev_to, recent_from, recent_to = windows(end)

    def payload_for(a, b):
        return {
            "input": {
                "bounds": {"bbox": farm["bbox"], "geometry": farm["geometry"],
                           "properties": {"crs": "http://www.opengis.net/def/crs/EPSG/0/4326"}},
                "data": [{"type": "sentinel-2-l2a", "dataFilter": {
                    "timeRange": {"from": f"{a}T00:00:00Z", "to": f"{b}T23:59:59Z"},
                    "maxCloudCoverage": 30, "mosaickingOrder": "leastCC"}}],
            },
            "output": {"width": farm["width"], "height": farm["height"],
                       "responses": [{"identifier": "default", "format": {"type": "image/tiff"}}]},
            "evalscript": CHANGE_EVALSCRIPT,
        }

    force = bool(request.args.get("refresh"))
    try:
        recent, c1 = fetch_cached(payload_for(recent_from, recent_to), "tif", force)
        prev, c2 = fetch_cached(payload_for(prev_from, prev_to), "tif", force)
        result = change_map(recent, prev, farm)
    except ValueError as e:
        return jsonify(error=str(e)), 422
    except Exception as e:
        return jsonify(error=str(e)), 502
    result.update(windows={"prev_from": str(prev_from), "prev_to": str(prev_to),
                           "recent_from": str(recent_from), "recent_to": str(recent_to)},
                  cache="HIT" if c1 == c2 == "HIT" else "MISS")
    return jsonify(result)


# ---------------- Farm water stress (the whole farm is one unit): plant response + water supply ----------------
SETTINGS_FILE = os.path.join(HERE, "farm_settings.json")   # the farm's weekly irrigation, entered once
KC = 0.95                        # date palm crop coefficient (starting value; adjust after local checks)
IRRIG_EFF = 0.9                  # share of applied water that reaches the palms (drip / bubbler)
BALANCE_DAYS = 14                # water balance period
CUR_DAYS, GAP_DAYS = 10, 28      # NDMI: latest 10 days vs the same-length window 28 days earlier
NDMI_DROP = 0.05                 # NDMI fell by at least this = "declining"
DEFICIT_PCT = 15                 # supply short of demand by at least this % = "deficit"
RAIN_MIN, RAIN_EFF = 5, 0.8      # daily rain under RAIN_MIN mm is ignored; above it 80% counts
ET0_UP_PCT, HOT_C, HOT_DAYS = 15, 45, 3   # "urgent": ET0 up this % on the week before, or this many days at HOT_C or above

# state -> colour, plain words, action. {mm} and {m3} are filled with the weekly shortfall.
STATES = {
    "normal": {"rank": 0, "color": "#2E7D4F", "title": "Looks fine",
               "explain": "Plants and water supply both look normal.",
               "action": "Keep your current irrigation schedule."},
    "unknown": {"rank": 1, "color": "#8A948D", "title": "We need a bit more information"},
    "early": {"rank": 2, "color": "#F5B63B", "title": "Needs a little more water",
              "explain": "Plants look fine so far, but your farm is getting less water than palms are likely using.",
              "action": "Add about {m3} m³ per hectare each week ({mm} mm), or check that every line delivered what you planned. Look again in a week."},
    "investigate": {"rank": 3, "color": "#E8871E", "title": "Plants are drying, water looks enough",
                    "explain": "The canopy is drying even though water supply looks sufficient on paper. The cause may not be water.",
                    "action": "Walk the farm this week, starting with the weakest areas on the crop health map. Check emitters and valves, uneven delivery, salty or waterlogged soil, pests such as red palm weevil, and recent pruning or harvest work."},
    "high": {"rank": 4, "color": "#B3261E", "title": "Plants are drying and water is short",
             "explain": "Plants are drying and your farm is getting less water than it needs.",
             "action": "Inspect first, within 2 days. Add about {m3} m³ per hectare each week ({mm} mm), check for faults, and irrigate at night or early morning."},
}


def read_settings():
    if not os.path.exists(SETTINGS_FILE):
        return {}
    with open(SETTINGS_FILE) as f:
        return json.load(f)


@app.get("/api/farm-settings")
def get_farm_settings():
    return jsonify(read_settings())


@app.put("/api/farm-settings")
def put_farm_settings():
    data = request.get_json(force=True) or {}
    with open(SETTINGS_FILE, "w") as f:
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


def weather_summary(wx, end):
    days = [(end - timedelta(days=i)).isoformat() for i in range(BALANCE_DAYS)]     # newest first
    rows = [wx[d] for d in days if d in wx and wx[d]["et0"] is not None]
    if len(rows) < 0.7 * BALANCE_DAYS:
        raise ValueError("weather data is missing for these dates")
    et0_sum = sum(r["et0"] for r in rows) / len(rows) * BALANCE_DAYS
    rain_eff = sum(RAIN_EFF * (r["rain"] or 0) for r in rows if (r["rain"] or 0) >= RAIN_MIN)
    week = [wx[d] for d in days[:7] if d in wx and wx[d]["et0"] is not None]
    before = [wx[d] for d in days[7:] if d in wx and wx[d]["et0"] is not None]
    now_et0 = sum(r["et0"] for r in week) / len(week) if week else None
    prev_et0 = sum(r["et0"] for r in before) / len(before) if before else None
    change = 100 * (now_et0 - prev_et0) / prev_et0 if now_et0 is not None and prev_et0 else None
    hot = sum(1 for r in week if (r["tmax"] or 0) >= HOT_C)
    return {"et0_sum": et0_sum, "rain_eff": rain_eff, "et0_recent": now_et0, "et0_prev": prev_et0,
            "et0_change_pct": change, "hot_days": hot,
            "urgent": bool((change is not None and change >= ET0_UP_PCT) or hot >= HOT_DAYS)}


def farm_ndmi(geometry, mid_lat, end, force):
    """Mean NDMI of the farm: latest CUR_DAYS vs the same-length window GAP_DAYS earlier."""
    start = end - timedelta(days=GAP_DAYS + CUR_DAYS - 1)
    payload = {
        "input": {"bounds": {"geometry": geometry, "properties": {"crs": "http://www.opengis.net/def/crs/EPSG/0/4326"}},
                  "data": [{"type": "sentinel-2-l2a", "dataFilter": {"maxCloudCoverage": 80}}]},
        "aggregation": {"timeRange": {"from": f"{start}T00:00:00Z", "to": f"{end + timedelta(days=1)}T00:00:00Z"},
                        "aggregationInterval": {"of": "P1D"}, "evalscript": STATS_EVALSCRIPT,
                        "resx": 10 / (111320 * math.cos(math.radians(mid_lat))), "resy": 10 / 110540},
        "calculations": {"default": {}},
    }
    content, _ = fetch_cached(payload, "json", force, url=PROVIDER["stats"])
    points = parse_stats(json.loads(content))
    cur_from, prev_to = (end - timedelta(days=CUR_DAYS - 1)).isoformat(), (end - timedelta(days=GAP_DAYS)).isoformat()

    def mean(a, b):
        v = [p["ndmi"] for p in points if a <= p["date"] <= b]
        return (sum(v) / len(v) if v else None), len(v)

    cur, n_cur = mean(cur_from, end.isoformat())
    prev, n_prev = mean(start.isoformat(), prev_to)
    change = cur - prev if cur is not None and prev is not None else None
    return {"current": cur, "previous": prev, "change": change, "n_current": n_cur, "n_previous": n_prev,
            "declining": (change <= -NDMI_DROP) if change is not None else None}


def farm_result(feature, end, wx, force):
    props = feature.get("properties") or {}
    geometry = feature["geometry"]
    ring = geometry["coordinates"][0]
    area_m2 = ring_area_m2(ring)
    mid_lat = sum(c[1] for c in ring) / len(ring)
    irr_week = irrigation_mm_week(props, area_m2)

    plants, error = {"current": None, "previous": None, "change": None, "declining": None, "n_current": 0, "n_previous": 0}, None
    try:
        plants = farm_ndmi(geometry, mid_lat, end, force)
    except Exception as e:
        error = str(e)

    water = None
    if irr_week is not None:
        etc = KC * wx["et0_sum"]
        irr = irr_week * BALANCE_DAYS / 7 * IRRIG_EFF
        deficit = etc - wx["rain_eff"] - irr
        pct = 100 * deficit / etc if etc > 0 else 0
        week_mm = max(0.0, deficit) / BALANCE_DAYS * 7
        water = {"etc_mm": etc, "rain_eff_mm": wx["rain_eff"], "irrigation_eff_mm": irr, "deficit_mm": deficit,
                 "deficit_pct": pct, "deficit": pct >= DEFICIT_PCT,
                 "shortfall_mm_week": week_mm, "shortfall_m3_ha_week": week_mm * 10}

    declining = plants["declining"]
    has_plants, has_water = declining is not None, water is not None
    if has_plants and has_water:
        state = "high" if declining and water["deficit"] else "investigate" if declining else "early" if water["deficit"] else "normal"
    else:
        state = "unknown"
    meta = STATES[state]
    if state == "unknown":
        if not has_plants and not has_water:
            explain = "We have no clear satellite photo of your farm yet, and no irrigation entered."
            action = "Enter the water your farm gets each week. We will check again with the next clear photo."
        elif has_plants:
            explain = ("Plants look like they are drying" if declining else "Plants look stable") + ", but we do not know how much water your farm gets."
            action = "Enter the water your farm gets each week to complete the check."
        else:
            explain = ("No clear satellite photo of your farm in the last weeks, so we cannot see how the plants are doing. "
                       f"Water supply looks {'short' if water['deficit'] else 'sufficient'} on paper.")
            action = "We will check again with the next clear photo."
    else:
        mm = max(5, int(round(water["shortfall_mm_week"] / 5.0)) * 5)       # round to something easy to apply
        fmt = {"mm": mm, "m3": mm * 10}
        explain, action = meta["explain"], meta["action"].format(**fmt)
    urgent = wx["urgent"] and bool(water and water["deficit"])
    if urgent:
        explain += " Hot, dry weather is raising water demand, so act sooner."
    return {
        "id": props.get("id"), "name": props.get("name") or "Block", "area_ha": area_m2 / 10000,
        "state": state, "color": meta["color"], "title": meta["title"], "explanation": explain, "action": action,
        "urgent": urgent, "score": meta["rank"] + (1 if urgent else 0),
        "plants": plants, "water": water, "irrigation_mm_week": irr_week, "error": error,
    }


@app.get("/api/waterstress")
def waterstress():
    features = read_boundary().get("features", [])
    if not features:
        return jsonify(error="Draw your farm boundary first."), 400
    geometry = features[0]["geometry"]
    ring = geometry["coordinates"][0]
    lat, lon = sum(c[1] for c in ring) / len(ring), sum(c[0] for c in ring) / len(ring)
    end, force = end_date(), bool(request.args.get("refresh"))
    try:
        wx = weather_summary(get_weather(lat, lon), end)
    except Exception as e:
        return jsonify(error=f"Could not get weather data: {e}"), 502
    farm = {"geometry": geometry, "properties": {"name": "My farm", **read_settings()}}
    return jsonify(
        result=farm_result(farm, end, wx, force), weather=wx, as_of=str(end),
        settings={"kc": KC, "irrigation_efficiency": IRRIG_EFF, "balance_days": BALANCE_DAYS, "ndmi_drop": NDMI_DROP,
                  "deficit_pct": DEFICIT_PCT, "current_days": CUR_DAYS, "gap_days": GAP_DAYS},
    )


if __name__ == "__main__":
    app.run(debug=True, port=5000)
