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
    },
    "cdse": {
        "token": "https://identity.dataspace.copernicus.eu/auth/realms/CDSE/protocol/openid-connect/token",
        "process": "https://sh.dataspace.copernicus.eu/api/v1/process",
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
    with open(BOUNDARY_FILE, "w") as f:
        json.dump(request.get_json(force=True), f)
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


def fetch_cached(payload, ext, force=False):
    """POST to the Process API, or reuse the saved response for an identical request."""
    key = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    path = os.path.join(CACHE_DIR, f"{key}.{ext}")
    if os.path.exists(path) and not force:
        with open(path, "rb") as f:
            return f.read(), "HIT"
    r = requests.post(
        PROVIDER["process"],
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


if __name__ == "__main__":
    app.run(debug=True, port=5000)
