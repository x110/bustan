"""Prototype 2: planting grid from the counted palms (neighbour vectors), and the palm count the grid implies."""
import io, json, math, sys
import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage
from scipy.spatial import cKDTree
sys.path.insert(0, "app")
import server

def centres(ring):
    Z, n = server.CROWN_ZOOM, 2 ** server.CROWN_ZOOM
    xy = lambda lon, lat: ((lon + 180) / 360 * n * 256, (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n * 256)
    pts = np.array([xy(c[0], c[1]) for c in ring])
    x0, y0 = np.floor(pts.min(0)).astype(int) - 2; x1, y1 = np.ceil(pts.max(0)).astype(int) + 2
    tx0, ty0, tx1, ty1 = x0 // 256, y0 // 256, x1 // 256, y1 // 256
    mos = Image.new("RGB", ((tx1 - tx0 + 1) * 256, (ty1 - ty0 + 1) * 256))
    for tx in range(tx0, tx1 + 1):
        for ty in range(ty0, ty1 + 1):
            mos.paste(Image.open(io.BytesIO(server.esri_tile(Z, tx, ty))).convert("RGB"), ((tx - tx0) * 256, (ty - ty0) * 256))
    a = np.asarray(mos.crop((x0 - tx0 * 256, y0 - ty0 * 256, x1 - tx0 * 256, y1 - ty0 * 256))).astype("float32")
    H, W = a.shape[:2]
    poly = Image.new("1", (W, H), 0); ImageDraw.Draw(poly).polygon([(float(px - x0), float(py - y0)) for px, py in pts], fill=1)
    inside = np.asarray(poly, bool)
    mpp = 156543.03392 * math.cos(math.radians(sum(c[1] for c in ring) / len(ring))) / n
    R, G, B = a[..., 0], a[..., 1], a[..., 2]
    bright = (R + G + B) / 3; teal = ((G + B) / 2 - R) / (R + G + B + 1) * 3
    crown = ndimage.binary_opening((teal > server.CROWN_TEAL) & (bright < server.CROWN_DARK), iterations=1)
    score = ndimage.gaussian_filter(np.clip(teal, 0, None) * np.clip(1 - bright / 140, 0, None), 1.2 / mpp)
    sep = max(3, int(round(server.CROWN_SEP_M / mpp)))
    peaks = (score == ndimage.maximum_filter(score, size=sep)) & ndimage.binary_erosion(crown, iterations=1) & inside
    lab, k = ndimage.label(peaks)
    c = np.array(ndimage.center_of_mass(peaks, lab, range(1, k + 1))) * mpp      # metres (y, x)
    return c, mpp, crown & inside, inside

for f in sys.argv[1:]:
    ring = json.load(open(f))["features"][0]["geometry"]["coordinates"][0]
    c, mpp, crown_in, inside = centres(ring)
    tree = cKDTree(c)
    d, idx = tree.query(c, k=5)
    vec = (c[idx[:, 1:]] - c[:, None, :]).reshape(-1, 2)              # 4 nearest neighbours of every palm
    L = np.hypot(vec[:, 0], vec[:, 1]); ang = np.degrees(np.arctan2(vec[:, 0], vec[:, 1])) % 180
    ok = L < 15; L, ang = L[ok], ang[ok]
    h, e = np.histogram(ang, bins=36, range=(0, 180))
    h = h + np.roll(h, 1) + np.roll(h, -1)                            # smooth (wraps at 180)
    a1 = (e[np.argmax(h)] + 2.5) % 180
    dist = lambda a, b: np.minimum(abs(a - b) % 180, 180 - abs(a - b) % 180)
    s1 = np.median(L[dist(ang, a1) < 12])
    far = dist(ang, a1) > 45
    h2, _ = np.histogram(ang[far], bins=36, range=(0, 180)); h2 = h2 + np.roll(h2, 1) + np.roll(h2, -1)
    a2 = (e[np.argmax(h2)] + 2.5) % 180
    s2 = np.median(L[dist(ang, a2) < 12])
    cell = s1 * s2 * math.sin(math.radians(dist(a1, a2)))
    area = server.ring_area_m2(ring)
    step = math.sqrt(cell)
    planted = ndimage.binary_closing(ndimage.binary_dilation(crown_in, iterations=max(1, int(step / 2 / mpp))), iterations=max(1, int(step / mpp))) & inside
    planted_m2 = planted.sum() * mpp * mpp
    print(f"   planted area {planted_m2/1e4:.2f} ha of {inside.sum()*mpp*mpp/1e4:.2f} -> expected {planted_m2/cell:.0f} palms")
    print(f.split('/')[-1], f"palms {len(c)} | spacing {s1:.1f} m along {a1:.0f}°, {s2:.1f} m along {a2:.0f}° (angle {dist(a1,a2):.0f}°) "
          f"| cell {cell:.0f} m² = {1e4/cell:.0f}/ha | grid fits {area/cell:.0f} on {area/1e4:.2f} ha")
