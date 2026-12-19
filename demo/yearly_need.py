"""Weekly water a palm farm needs all year (real weather, the app's factors) against one fixed weekly amount,
and the water saved over the year by following the need. Writes demo/lookback/yearly_need.json.
Uses the same factors as app/server.py: Kc 0.95, 90% of irrigation reaches the palms, rain on days of 5 mm or more, 80% counted."""
import json, math, sys
from datetime import date, timedelta
from pathlib import Path
import urllib.request

KC, IRRIG_EFF, RAIN_MIN, RAIN_EFF = 0.95, 0.9, 5, 0.8
YEAR = int(sys.argv[1]) if len(sys.argv) > 1 else 2025
ROOT = Path(__file__).resolve().parent.parent
ring = json.loads((ROOT / "app/farm.geojson").read_text())["features"][0]["geometry"]["coordinates"][0]
lat, lon = sum(c[1] for c in ring) / len(ring), sum(c[0] for c in ring) / len(ring)
kx, ky = 111320 * math.cos(math.radians(lat)), 110540
pts = [(c[0] * kx, c[1] * ky) for c in ring]
area_m2 = abs(sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(pts, pts[1:] + pts[:1]))) / 2

url = (f"https://archive-api.open-meteo.com/v1/archive?latitude={lat:.3f}&longitude={lon:.3f}"
       f"&start_date={YEAR}-01-01&end_date={YEAR}-12-31&daily=et0_fao_evapotranspiration,precipitation_sum&timezone=Asia%2FDubai")
d = json.loads(urllib.request.urlopen(url, timeout=60).read())["daily"]
days = [(date.fromisoformat(t), e or 0.0, r or 0.0) for t, e, r in zip(d["time"], d["et0_fao_evapotranspiration"], d["precipitation_sum"])]

weeks = []
for i in range(0, 52 * 7, 7):
    blk = days[i:i + 7]
    et0 = sum(e for _, e, _ in blk)
    rain = sum(RAIN_EFF * r for _, _, r in blk if r >= RAIN_MIN)
    used = KC * et0
    to_give = max(0.0, used - rain) / IRRIG_EFF          # irrigation to apply so the palms get what they use
    weeks.append({"start": blk[0][0].isoformat(), "et0_mm": round(et0, 2), "rain_counted_mm": round(rain, 2),
                  "used_mm": round(used, 2), "irrigation_needed_mm": round(to_give, 2)})

fixed = math.ceil(max(w["irrigation_needed_mm"] for w in weeks))   # one setting that covers the hottest week
for w in weeks:
    w["saved_mm"] = round(fixed - w["irrigation_needed_mm"], 2)
total_mm = sum(w["saved_mm"] for w in weeks)
out = {"year": YEAR, "lat": round(lat, 4), "lon": round(lon, 4), "area_ha": round(area_m2 / 1e4, 2),
       "factors": {"kc": KC, "irrigation_efficiency": IRRIG_EFF, "rain_min_mm": RAIN_MIN, "rain_eff": RAIN_EFF},
       "fixed_mm_week": fixed, "fixed_m3_year": round(fixed * 52 * area_m2 / 1000),
       "needed_m3_year": round(sum(w["irrigation_needed_mm"] for w in weeks) * area_m2 / 1000),
       "saved_mm_year": round(total_mm, 1), "saved_m3_year": round(total_mm * area_m2 / 1000),
       "source": "Open-Meteo historical weather API (ERA5)", "weeks": weeks}
(ROOT / "demo/lookback").mkdir(exist_ok=True)
(ROOT / "demo/lookback/yearly_need.json").write_text(json.dumps(out, indent=1))
print({k: v for k, v in out.items() if k != "weeks"})
print("weekly need min/max:", min(w["irrigation_needed_mm"] for w in weeks), max(w["irrigation_needed_mm"] for w in weeks))
