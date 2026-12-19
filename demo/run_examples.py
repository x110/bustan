"""Run Bustan's method on the three example farms without the browser, and print what the app would show.

    cd demo && python run_examples.py          (needs app/.env with Sentinel Hub or CDSE keys; uses app/requirements.txt)

Every number comes from live data: the high-resolution photo (Esri World Imagery), Sentinel-2 and Open-Meteo weather.
"""
import json, sys
from datetime import date
from pathlib import Path

APP = Path(__file__).resolve().parent.parent / "app"
sys.path.insert(0, str(APP))
import server  # noqa: E402  (loads app/.env itself; nothing secret is printed)

FARMS = [("Example 1: Saih Al Khair", "paper-farm1-saih-al-khair"),
         ("Example 2: Al Thrwania", "paper-farm5-al-thrwania"),
         ("Example 3: Liwa", "example-liwa-22ha")]

for name, f in FARMS:
    g = json.loads((Path(__file__).parent / "farms" / f"{f}.geojson").read_text())
    geom = (g["features"][0] if "features" in g else g)["geometry"]
    ring = geom["coordinates"][0]
    lat, lon = sum(p[1] for p in ring) / len(ring), sum(p[0] for p in ring) / len(ring)
    c = server.crown_map(ring)
    wb = server.water_blocks(ring, geom, server.get_weather(lat, lon), date.today())
    bl = wb["blocks"]
    litres_day = sum(b["m3_week"] for b in bl) / 7 * 1000
    palms = sum(b["palms"] for b in bl)
    print(f"\n{name}: {c['area_ha']:.1f} ha")
    print(f"  palms: {c['palms']} separate crowns found, {palms:.0f} used (touching crowns counted by area)")
    print(f"  crown cover {c['fgc'] / (1 - server.FROND_GAP):.0%}, shade (FGC) {c['fgc']:.0%}")
    print(f"  this week: {litres_day:,.0f} L a day = {litres_day / palms:.0f} L per palm a day, in {wb['n_blocks']} blocks ({wb['layout']})")
    for b in bl:
        flag = "  check on the ground" if b["check"] else ""
        print(f"    {b['name']:>8}: {b['area_m2'] / 1e4:.2f} ha, {b['palms']:.0f} palms, FGC {b['fgc']:.0%} -> Kc {b['kc']:.2f}, "
              f"{b['litres_palm_day']:.0f} L/palm/day; Sentinel-2 FGC {b['s2']['fgc']:.0%}{flag}")
    print(f"  Sentinel-2 photo of {wb.get('s2_date')}")
