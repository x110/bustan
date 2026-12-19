"""Paper method, step 1: crown cover of a farm outline from high-resolution imagery (Esri World Imagery, zoom 18,
about 0.55 m per pixel), the automated stand-in for drawing ellipses around crowns on Google Earth (Al-Muaini et al. 2019,
Agric. Water Manage. 223, section 2). Crowns are told from sand and shadow by colour (green/teal against grey-brown).
Usage: paper_crowns.py farm.geojson out_prefix   -> out_prefix.json and out_prefix_mask.png"""
import io, json, math, sys
import numpy as np, requests
from PIL import Image
from matplotlib.path import Path as MPath

ring = json.load(open(sys.argv[1]))["features"][0]["geometry"]["coordinates"][0]
out = sys.argv[2]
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
yy, xx = np.mgrid[0:a.shape[0], 0:a.shape[1]]
inside = MPath(pts - [tx0 * 256, ty0 * 256]).contains_points(np.c_[xx.ravel() + 0.5, yy.ravel() + 0.5]).reshape(a.shape[:2])
R, G, B = a[..., 0], a[..., 1], a[..., 2]
teal = ((G + B) / 2 - R) / (R + G + B + 1) * 3            # crowns are green/teal; sand and shadows are grey-brown
dark = (R + G + B) / 3 < 110                              # crowns are also dark; paved tracks, roofs and water are pale
res_bright = float(((R + G + B) / 3)[inside & (teal > 0.25)].mean())
res = {"outline": sys.argv[1], "pixels_inside": int(inside.sum()), "m_per_pixel": 156543.03 * math.cos(math.radians(ring[0][1])) / 2 ** Z}
for k in (0.15, 0.25, 0.35):
    res[f"crown_cover_k{k}"] = float(((teal > k) & dark)[inside].mean())
json.dump(res, open(out + ".json", "w"), indent=1)
crop = (slice(int(y0 - ty0 * 256), int(y1 - ty0 * 256)), slice(int(x0 - tx0 * 256), int(x1 - tx0 * 256)))
ov = a.copy(); m = (teal > 0.25) & dark & inside; ov[m] = ov[m] * 0.35 + np.array([255, 0, 255]) * 0.65
ov[~inside] = ov[~inside] * 0.45
Image.fromarray(np.hstack([a[crop], ov[crop]]).astype("uint8")).save(out + "_mask.png")
print(json.dumps(res))
