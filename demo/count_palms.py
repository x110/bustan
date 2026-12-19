"""Prototype: count palm crowns on Esri World Imagery (zoom 18) inside a farm outline.
Crown pixels: teal colour and dark (as paper_crowns.py). Crown centres: peaks of the distance-to-edge of the crown mask,
at least MIN_SEP_M apart. Usage: count_palms.py farm.geojson out_prefix [min_sep_m]"""
import io, json, math, sys
import numpy as np, requests
from PIL import Image, ImageDraw
from matplotlib.path import Path as MPath
from scipy import ndimage

ring = json.load(open(sys.argv[1]))["features"][0]["geometry"]["coordinates"][0]
out = sys.argv[2]; MIN_SEP_M = float(sys.argv[3]) if len(sys.argv) > 3 else 5.0
Z = 18
def xy(lon, lat):
    n = 2 ** Z
    return (lon + 180) / 360 * n * 256, (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n * 256
pts = np.array([xy(*c[:2]) for c in ring])
x0, y0 = pts.min(0) - 20; x1, y1 = pts.max(0) + 20
tx0, ty0, tx1, ty1 = int(x0 // 256), int(y0 // 256), int(x1 // 256), int(y1 // 256)
im = Image.new("RGB", ((tx1 - tx0 + 1) * 256, (ty1 - ty0 + 1) * 256))
s = requests.Session(); s.headers["User-Agent"] = "farm-map-check"
for tx in range(tx0, tx1 + 1):
    for ty in range(ty0, ty1 + 1):
        r = s.get(f"https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{Z}/{ty}/{tx}", timeout=30)
        im.paste(Image.open(io.BytesIO(r.content)).convert("RGB"), ((tx - tx0) * 256, (ty - ty0) * 256))
a = np.asarray(im).astype(float)
mpp = 156543.03 * math.cos(math.radians(ring[0][1])) / 2 ** Z
yy, xx = np.mgrid[0:a.shape[0], 0:a.shape[1]]
inside = MPath(pts - [tx0 * 256, ty0 * 256]).contains_points(np.c_[xx.ravel() + 0.5, yy.ravel() + 0.5]).reshape(a.shape[:2])
R, G, B = a[..., 0], a[..., 1], a[..., 2]
teal = ((G + B) / 2 - R) / (R + G + B + 1) * 3
crown = (teal > 0.25) & ((R + G + B) / 3 < 110)
crown = ndimage.binary_opening(crown, iterations=1)                 # drop single-pixel specks
# crown-ness: dark and teal; crowns are darkest and most solid at their centre, so peaks of the smoothed score are crown centres
score = np.clip(teal, 0, None) * np.clip(1 - (R + G + B) / 3 / 140, 0, None)
score = ndimage.gaussian_filter(score, 1.2 / mpp)                 # smooth over about a crown radius
sep_px = max(3, int(round(MIN_SEP_M / mpp)))
peaks = (score == ndimage.maximum_filter(score, size=sep_px)) & ndimage.binary_erosion(crown, iterations=1) & inside
lab, n = ndimage.label(peaks)
cy, cx = np.array(ndimage.center_of_mass(peaks, lab, range(1, n + 1))).T if n else ([], [])
area_ha = inside.sum() * mpp * mpp / 1e4
res = {"outline": sys.argv[1], "m_per_pixel": mpp, "area_ha_pixels": area_ha, "palms": int(n), "palms_per_ha": n / area_ha,
       "crown_cover": float(crown[inside].mean()), "min_sep_m": MIN_SEP_M}
json.dump(res, open(out + ".json", "w"), indent=1)
ox, oy = int(x0 - tx0 * 256), int(y0 - ty0 * 256)
vis = Image.fromarray(a.astype("uint8")).crop((ox, oy, int(x1 - tx0 * 256), int(y1 - ty0 * 256))).resize(
    (int((x1 - x0) * 2), int((y1 - y0) * 2)), Image.NEAREST)
d = ImageDraw.Draw(vis)
for y, x in zip(cy, cx):
    X, Y = (x - ox) * 2, (y - oy) * 2
    d.ellipse([X - 3, Y - 3, X + 3, Y + 3], fill=(255, 40, 40))
d.line([((px - tx0 * 256 - ox) * 2, (py - ty0 * 256 - oy) * 2) for px, py in pts] , fill=(255, 220, 0), width=2)
vis.save(out + "_count.png")
print(json.dumps(res))
