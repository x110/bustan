"""Baseline: what the current app (app/server.py as it is) says about palm water use on the paper's farms.
Runs the app's own code through Flask's test client against a saved farm outline; touches no app files.
Usage: baseline_etc.py OUT_DIR farm_name=path/to/farm.geojson:palms_per_ha ..."""
import importlib.util, json, sys, time, tempfile, shutil
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
from dotenv import load_dotenv
load_dotenv(ROOT / "app/.env")
spec = importlib.util.spec_from_file_location("srv", ROOT / "app/server.py")
srv = importlib.util.module_from_spec(spec); spec.loader.exec_module(srv)
srv.CACHE_DIR = str(ROOT / "app/cache")
srv.APP_PASSWORD = ""                       # test client only; the running server is not touched
tmp = Path(tempfile.mkdtemp())
srv.SETTINGS_FILE = str(tmp / "settings.json")
shutil.copy(ROOT / "app/farm_settings.json", srv.SETTINGS_FILE)   # same irrigation as the app: 30 mm a week
client = srv.app.test_client()

out_dir = Path(sys.argv[1]); out_dir.mkdir(parents=True, exist_ok=True)
dates = [date(2025, m, 15) for m in range(1, 13)]
result = {"code": "app/server.py at git " + __import__("subprocess").run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
          capture_output=True, text=True).stdout.strip(), "settings": json.load(open(srv.SETTINGS_FILE)), "farms": {}}
for arg in sys.argv[2:]:
    name, rest = arg.split("=", 1); path, density = rest.rsplit(":", 1); density = float(density)
    srv.BOUNDARY_FILE = str(ROOT / path)
    m2_per_palm = 10000 / density
    farm = srv.farm_setup(); ring = farm["geometry"]["coordinates"][0]
    lat, lon = sum(c[1] for c in ring) / len(ring), sum(c[0] for c in ring) / len(ring)
    # (a) the app itself, today (the GitHub version only has weather for about the last 60 days)
    today = date.today()
    r = client.get(f"/api/waterstress?to={today}").get_json()
    w = r.get("water") or {}
    app_today = {"date": str(today), "state": r["state"], "title": r.get("title"), "action": r.get("action"),
                 "et0_14d_mm": w.get("et0_mm"), "et0_per_day": (w["et0_mm"] / w["days"]) if w else None, "kc": w.get("kc"),
                 "etc_14d_mm": w.get("need_mm"), "etc_l_palm_day": (w["need_mm"] / w["days"] * m2_per_palm) if w else None,
                 "given_14d_mm": w.get("given_mm"), "rain_counted_mm": w.get("rain_counted_mm"), "deficit_pct": w.get("deficit_pct"),
                 "plants": r.get("plants"), "errors": [e for e in (r.get("plants_error"), r.get("water_error")) if e]}
    # (b) the app's formula (Kc x ET0, 14 days ending on the 15th) over 2025, with Open-Meteo archive weather
    import requests
    a = requests.get("https://archive-api.open-meteo.com/v1/archive", timeout=60, params={
        "latitude": lat, "longitude": lon, "timezone": "Asia/Dubai", "start_date": "2025-01-01", "end_date": "2025-12-31",
        "daily": "et0_fao_evapotranspiration,precipitation_sum"}).json()["daily"]
    wx = {t: (e, p) for t, e, p in zip(a["time"], a["et0_fao_evapotranspiration"], a["precipitation_sum"])}
    rows = []
    for d in dates:
        days = [(d - timedelta(days=i)).isoformat() for i in range(srv.BALANCE_DAYS)]
        et0_day = sum(wx[x][0] for x in days) / len(days)
        etc_day = srv.KC * et0_day
        rows.append({"date": str(d), "et0_per_day": et0_day, "kc": srv.KC, "etc_mm_day": etc_day, "etc_l_palm_day": etc_day * m2_per_palm})
    et0_year = sum(v[0] for v in wx.values() if v[0] is not None)
    etc_year_mm = srv.KC * et0_year
    result["farms"][name] = {"outline": path, "area_ha": srv.ring_area_m2(ring) / 1e4, "palms_per_ha_paper": density,
                             "m2_per_palm": m2_per_palm, "et0_2025_mm": et0_year, "kc": srv.KC, "etc_2025_mm": etc_year_mm,
                             "etc_2025_kl_per_palm": etc_year_mm * m2_per_palm / 1000, "app_today": app_today, "months": rows}
(out_dir / "current_app.json").write_text(json.dumps(result, indent=1))

# readable table
paper = {1: 88, 2: 113, 3: 144, 4: 167, 5: 184, 6: 190, 7: 185, 8: 169, 9: 146, 10: 118, 11: 95, 12: 81}
lines = [f"# Current app (before changes, Kc fixed at 0.95) ({result['code']}), irrigation {result['settings']}", ""]
for name, f in result["farms"].items():
    lines += [f"## {name}: {f['area_ha']:.2f} ha, {f['palms_per_ha_paper']:.0f} palms/ha ({f['m2_per_palm']:.0f} m² each)",
              f"App today ({f['app_today']['date']}): **{f['app_today']['title']}** ({f['app_today']['state']}). ET0 {f['app_today']['et0_per_day']:.1f} mm/day, "
              f"Kc {f['app_today']['kc']}, ETc {f['app_today']['etc_14d_mm']:.1f} mm over 14 days = {f['app_today']['etc_l_palm_day']:.0f} L/palm/day; "
              f"given {f['app_today']['given_14d_mm']:.1f} mm; {f['app_today']['deficit_pct']:.0f}% short. Action: {f['app_today']['action']} Errors: {f['app_today']['errors']}", "",
              f"Formula over 2025: ET0 {f['et0_2025_mm']:.0f} mm, Kc {f['kc']}, ETc {f['etc_2025_mm']:.0f} mm = **{f['etc_2025_kl_per_palm']:.0f} kL per palm a year** (paper: median commercial farm about 70)", "",
              "| 14 days to | ET0 mm/day | Kc | ETc mm/day | ETc L/palm/day | Paper Table 3 L/palm/day (ICBA, 8x8 m) |", "|---|---|---|---|---|---|"]
    for r in f["months"]:
        m = int(r["date"][5:7])
        lines.append(f"| {r['date']} | {r['et0_per_day']:.1f} | {r['kc']} | {r['etc_mm_day']:.1f} | {r['etc_l_palm_day']:.0f} | {paper[m]} |")
    lines.append("")
(out_dir / "current_app.md").write_text("\n".join(lines))
print("\n".join(lines))
