"""Prototype: planting grid from the crown image by autocorrelation, and the palm count the grid implies.
Usage: grid_palms.py farm.geojson [...]"""
import io, json, math, sys
import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage
sys.path.insert(0, "app")
import server

for f in sys.argv[1:]:
    ring = json.load(open(f))["features"][0]["geometry"]["coordinates"][0]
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
    score = ndimage.gaussian_filter(np.clip(teal, 0, None) * np.clip(1 - bright / 140, 0, None), 0.8 / mpp)
    v = np.where(inside, score - score[inside].mean(), 0)
    F = np.fft.rfft2(v, s=(2 * H, 2 * W))
    ac = np.fft.fftshift(np.fft.irfft2(F * np.conj(F), s=(2 * H, 2 * W)))
    norm = np.fft.fftshift(np.fft.irfft2(np.abs(np.fft.rfft2(inside.astype(float), s=(2 * H, 2 * W))) ** 2, s=(2 * H, 2 * W)))
    ac = ac / np.maximum(norm, 1)                     # correct for the overlap shrinking with the shift
    cy, cx = H, W
    rmax = int(16 / mpp); rmin = int(3 / mpp)
    win = ac[cy - rmax:cy + rmax + 1, cx - rmax:cx + rmax + 1] / ac[cy, cx]
    yy, xx = np.mgrid[-rmax:rmax + 1, -rmax:rmax + 1]; rr = np.hypot(yy, xx)
    pk = (win == ndimage.maximum_filter(win, size=int(2 / mpp) | 1)) & (rr >= rmin) & (rr <= rmax) & (win > 0.05)
    cand = sorted([(rr[i, j], yy[i, j], xx[i, j], win[i, j]) for i, j in zip(*np.nonzero(pk))])
    if not cand:
        print(f, "no grid found"); continue
    v1 = cand[0]
    v2 = None
    for c in cand[1:]:
        cosang = abs(v1[1] * c[1] + v1[2] * c[2]) / (v1[0] * c[0])
        if cosang < 0.8: v2 = c; break
    area_m2 = server.ring_area_m2(ring)
    if v2 is None:
        print(f, "only one direction", v1); continue
    cell = abs(v1[1] * v2[2] - v1[2] * v2[1]) * mpp * mpp
    expected = area_m2 / cell
    crowns = server.crown_map(ring)
    print(f.split('/')[-1], f"area {area_m2/1e4:.2f} ha | grid {v1[0]*mpp:.1f} m x {v2[0]*mpp:.1f} m (strength {v1[3]:.2f}, {v2[3]:.2f}) "
          f"cell {cell:.0f} m2 = {1e4/cell:.0f} palms/ha | grid fits {expected:.0f} palms | counted {crowns['palms']}")
