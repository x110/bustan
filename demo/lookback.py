"""Look back in time: ask the running app for its water stress answer every 2 weeks over the last 2 years.

Uses the app's own /api/waterstress?to=DATE, so every number comes from the same code farmers see.
It uses the farm outline and weekly irrigation saved in the app (it does not change them).
Writes demo/lookback/lookback.json. Make the chart with lookback_chart.py.
Run:  BUSTAN_URL=http://localhost:5001 .venv/bin/python lookback.py
"""
import json, sys, time
from datetime import date, timedelta
from pathlib import Path
from api import get

OUT = Path(__file__).parent / "lookback"
OUT.mkdir(exist_ok=True)
args = [a for a in sys.argv[1:] if not a.startswith("--")]
end = date.fromisoformat(args[0]) if args else date.today()
dates = [end - timedelta(days=14 * i) for i in range(52)][::-1]     # 52 checks, 2 weeks apart = 2 years

# Resume: with --retry, only the checks that failed last time are asked again (slowly, to stay under rate limits).
retry = "--retry" in sys.argv
old = json.loads((OUT / "lookback.json").read_text()) if retry and (OUT / "lookback.json").exists() else None
if old:
    dates = [date.fromisoformat(r["date"]) for r in old["rows"] if r["errors"]]
    print("retrying", [str(d) for d in dates])

farm = get("/api/boundary")
settings = get("/api/farm-settings")
rows = []
for d in dates:
    if old:
        time.sleep(20)
    try:
        r = get(f"/api/waterstress?to={d}")
    except Exception as e:
        r = {"error": str(e)}
    w, p = r.get("water") or {}, r.get("plants") or {}
    rows.append({
        "date": str(d), "state": r.get("state"), "title": r.get("title"), "action": r.get("action"),
        "need_mm_14d": w.get("need_mm"), "et0_mm_14d": w.get("et0_mm"), "rain_counted_mm": w.get("rain_counted_mm"),
        "reached_palms_mm_14d": (w.get("given_mm") or 0) + (w.get("rain_counted_mm") or 0) if w.get("irrigation_entered") else None,
        "balance_pct": w.get("excess_pct"),
        "ndmi_current": p.get("current"), "ndmi_previous": p.get("previous"), "ndmi_change": p.get("change"),
        "clear_photos": [p.get("n_current"), p.get("n_previous")],
        "drying_ha": (r.get("map") or {}).get("drying_ha"),
        "errors": [x for x in (r.get("plants_error"), r.get("water_error"), r.get("map_error"), r.get("error")) if x],
    })
    print(f"{d}  {str(r.get('state')):8}  need {w.get('need_mm') or 0:6.1f} mm/14d  "
          f"NDMI change {p.get('change') if p.get('change') is not None else '–'}  {rows[-1]['errors'] or ''}", flush=True)

if old:                                   # merge the new answers into the earlier run
    by_date = {r["date"]: r for r in rows}
    rows = [by_date.get(r["date"], r) for r in old["rows"]]
(OUT / "lookback.json").write_text(json.dumps({
    "made": str(date.today()), "farm": farm, "settings": settings, "area_ha": r.get("area_ha"), "rows": rows}, indent=1))
print("saved", OUT / "lookback.json")
