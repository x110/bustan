"""Calibrate canopy cover from Sentinel-2 NDVI against crowns counted on high-resolution imagery (Esri World Imagery,
the same imagery as the app's satellite view). Step 1: fetch both for the saved farm and save them for inspection."""
import io, json, math, sys
from datetime import date, timedelta
from pathlib import Path
import numpy as np, requests, tifffile
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
import server  # noqa: E402  (loads app/.env itself; nothing is printed)

OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "demo/calib"
OUT.mkdir(parents=True, exist_ok=True)
farm = server.farm_setup()
west, south, east, north = farm["bbox"]
W, H = farm["width"], farm["height"]

# Sentinel-2: NDVI from the clearest pass of the last 60 days, about 10 m pixels
end = date.today()
evalscript = """//VERSION=3
function setup(){return{input:["B04","B08","SCL","dataMask"],output:{bands:2,sampleType:"FLOAT32"}};}
function evaluatePixel(s){const bad=[3,8,9,10,11].indexOf(s.SCL)>=0;const v=(s.B08-s.B04)/(s.B08+s.B04);
return [(s.dataMask===1&&!bad&&isFinite(v))?v:-9, s.dataMask];}"""
payload = {"input": {"bounds": {"bbox": farm["bbox"], "properties": {"crs": "http://www.opengis.net/def/crs/EPSG/0/4326"}},
                     "data": [{"type": "sentinel-2-l2a", "dataFilter": {
                         "timeRange": {"from": f"{end - timedelta(days=60)}T00:00:00Z", "to": f"{end}T23:59:59Z"},
                         "maxCloudCoverage": 10, "mosaickingOrder": "leastCC"}}]},
           "output": {"width": W, "height": H, "responses": [{"identifier": "default", "format": {"type": "image/tiff"}}]},
           "evalscript": evalscript}
content, _ = server.fetch_cached(payload, "tif")
arr = tifffile.imread(io.BytesIO(content)).astype("float32")
if arr.shape[0] == 2: arr = np.moveaxis(arr, 0, -1)
np.save(OUT / "ndvi.npy", arr[..., 0])

# Esri World Imagery tiles at zoom 18 (about 0.55 m per pixel here)
Z = 18
def tile_xy(lon, lat):
    n = 2 ** Z
    x = (lon + 180) / 360 * n
    y = (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n
    return x, y
x0, y0 = tile_xy(west, north); x1, y1 = tile_xy(east, south)
tx0, ty0, tx1, ty1 = int(x0), int(y0), int(x1), int(y1)
mosaic = Image.new("RGB", ((tx1 - tx0 + 1) * 256, (ty1 - ty0 + 1) * 256))
s = requests.Session(); s.headers["User-Agent"] = "farm-map-calibration"
for tx in range(tx0, tx1 + 1):
    for ty in range(ty0, ty1 + 1):
        r = s.get(f"https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{Z}/{ty}/{tx}", timeout=30)
        r.raise_for_status()
        mosaic.paste(Image.open(io.BytesIO(r.content)).convert("RGB"), ((tx - tx0) * 256, (ty - ty0) * 256))
mosaic.save(OUT / "hires.png")
json.dump({"z": Z, "tx0": tx0, "ty0": ty0, "bbox": farm["bbox"], "W": W, "H": H,
           "ring": farm["geometry"]["coordinates"][0]}, open(OUT / "meta.json", "w"))
print("ndvi grid", arr.shape, "valid", int((arr[..., 0] > -9).sum()), "hires", mosaic.size)
