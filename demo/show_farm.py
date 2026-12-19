"""Draw a farm outline on Esri World Imagery (the app's satellite layer). Usage: show_farm.py farm.geojson out.png"""
import io, json, math, sys
import requests
from PIL import Image, ImageDraw

ring = json.load(open(sys.argv[1]))["features"][0]["geometry"]["coordinates"][0]
Z = int(sys.argv[3]) if len(sys.argv) > 3 else 18
def xy(lon, lat):
    n = 2 ** Z
    return (lon + 180) / 360 * n * 256, (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n * 256
pts = [xy(*c[:2]) for c in ring]
pad = 60
x0, y0 = min(p[0] for p in pts) - pad, min(p[1] for p in pts) - pad
x1, y1 = max(p[0] for p in pts) + pad, max(p[1] for p in pts) + pad
tx0, ty0, tx1, ty1 = int(x0 // 256), int(y0 // 256), int(x1 // 256), int(y1 // 256)
im = Image.new("RGB", ((tx1 - tx0 + 1) * 256, (ty1 - ty0 + 1) * 256))
s = requests.Session(); s.headers["User-Agent"] = "farm-map-check"
for tx in range(tx0, tx1 + 1):
    for ty in range(ty0, ty1 + 1):
        r = s.get(f"https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{Z}/{ty}/{tx}", timeout=30)
        im.paste(Image.open(io.BytesIO(r.content)).convert("RGB"), ((tx - tx0) * 256, (ty - ty0) * 256))
ox, oy = tx0 * 256, ty0 * 256
d = ImageDraw.Draw(im)
d.line([(x - ox, y - oy) for x, y in pts] + [(pts[0][0] - ox, pts[0][1] - oy)], fill=(255, 220, 0), width=3)
im = im.crop((int(x0 - ox), int(y0 - oy), int(x1 - ox), int(y1 - oy)))
im.save(sys.argv[2]); print(im.size)
