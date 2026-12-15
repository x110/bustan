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
import hmac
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

# Optional password. Set BUSTAN_PASSWORD in .env to ask for it before anything
# loads (needed when sharing through ngrok). Leave it empty for local use.
APP_PASSWORD = os.environ.get("BUSTAN_PASSWORD", "")


@app.before_request
def require_password():
    if not APP_PASSWORD:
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


# ---------------- Farm settings and weather (the water stress method is being redefined; nothing is calculated here now) ----------------
SETTINGS_FILE = os.path.join(HERE, "farm_settings.json")   # the farm's weekly irrigation, entered once


VEG_MIN = 0.2                    # Crop health zones: count only vegetated pixels (NDVI >= this) when asked, so bare sand and buildings are left out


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


# ================= Water stress (simple version) =================
# Plants: NDMI of the farm, median of the latest 21 days minus median of the 21 days before. A fall of 0.03 or more = drying.
# Water: what the palms use (Kc x ET0 over 14 days) against rain that counts and the irrigation the farmer entered.
# Answer: drying -> "drying"; else short on water -> "short"; else "ok". The map shows the pixels that are drying.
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
    irr_week = irrigation_mm_week(read_settings(), area_m2)

    plants, plants_error, water, water_error = None, None, None, None
    try:
        plants = plant_response(farm["geometry"], farm["mid_lat"], end, force)
    except Exception as e:
        plants_error = str(e)
    try:
        water = water_balance(get_weather(lat, lon), end, irr_week)
    except Exception as e:
        water_error = f"Could not get weather data: {e}"

    declining = plants["declining"] if plants else None
    short = water.get("short") if water else None
    has_irr = bool(water and water["irrigation_entered"])
    if declining:
        state = "drying"
    elif declining is None:
        state = "unknown"
    elif not has_irr:
        state = "unknown"
    else:
        state = "short" if short else "excess" if water.get("excess") else "ok"
    title, color, explain, action = ANSWERS[state]
    if state == "unknown":
        if declining is None:
            explain = "There are not enough clear satellite photos of your farm in the last weeks to see how the plants are doing."
            action = "We will check again with the next clear photos."
        else:
            explain = "Plants look stable, but we do not know how much water your farm gets."
            action = "Enter the water your farm gets each week to finish the check."
    elif state == "drying":
        if not has_irr:
            action = "Inspect the brown areas first. Enter the water your farm gets each week to see if supply is short."
        elif short:
            explain += " Your farm also gets less water than the palms are likely using."
            action = f"Inspect the brown areas first, within 2 days. Add about {water['add_mm_week']} mm per week ({water['add_mm_week'] * 10} m³ per hectare)."
        else:
            explain += (" Your farm also gets more water than the palms are likely using, so look for waterlogging, salt or root problems."
                        if water.get("excess") else " Water supply looks enough on paper, so the cause may not be water.")
            action = "Walk the brown areas this week. Check emitters and valves, uneven delivery, salty or waterlogged soil, pests such as red palm weevil, and recent pruning."
    elif state == "short":
        action = action.format(mm=water["add_mm_week"], m3=water["add_mm_week"] * 10)
    elif state == "excess":
        action = action.format(mm=water["cut_mm_week"], m3=water["cut_mm_week"] * 10)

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
                   settings={"drop": DROP, "kc": KC, "irrigation_efficiency": IRRIG_EFF, "balance_days": BALANCE_DAYS,
                             "deficit_pct": DEFICIT_PCT, "excess_pct": EXCESS_PCT, "rain_min": RAIN_MIN, "rain_eff": RAIN_EFF,
                             "current_days": CUR_DAYS, "gap_days": GAP_DAYS, "min_passes": MIN_PASSES, "veg_min": VEG_MIN})


if __name__ == "__main__":
    # Debug mode is only safe when nobody else can reach the app.
    app.run(debug=not APP_PASSWORD, port=5000)
