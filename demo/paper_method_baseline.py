"""Paper-method baseline (Al-Muaini et al. 2019, Agric. Water Manage. 223 and 211) for the paper's farms, 2025 weather.
FGC = crown cover x (1 - frond light transmission 0.10-0.15); LI = 0.82 FGC - 0.09; Kc = 0.95 LI; ETc = Kc x ET0; target = 1.5 ETc.
Crown cover comes from paper_crowns.py (low/central/high colour cut-offs give the range)."""
import json, sys
from datetime import date, timedelta
from pathlib import Path
import requests

OUT = Path(__file__).resolve().parent / "baseline"
FARMS = {"Farm 1 Saih Al Khair": ("paper_farm1.json", "farms/paper-farm1-saih-al-khair.geojson", 208),
         "Farm 5 Al Thrwania": ("paper_farm5.json", "farms/paper-farm5-al-thrwania.geojson", 163)}
TABLE3 = [88, 113, 144, 167, 184, 190, 185, 169, 146, 118, 95, 81]       # ICBA measured ETc, L/palm/day (8x8 m, LI 0.26)
def kc_from(crown, T=0.125):
    fgc = crown * (1 - T); li = 0.82 * fgc - 0.09
    return fgc, li, 0.95 * li

res, lines = {}, ["# Baseline: the paper's method on the paper's farms (2025 weather)", "",
    "FGC = crown cover on high-resolution imagery × (1 − 0.125 light through fronds); LI = 0.82 × FGC − 0.09; Kc = 0.95 × LI; "
    "ETc = Kc × ET₀ (Open-Meteo archive, daily); target irrigation = 1.5 × ETc. Range: crown cover from the three colour cut-offs "
    "and frond transmission 0.10–0.15.", ""]
for name, (cj, gj, dens) in FARMS.items():
    c = json.load(open(OUT / cj)); ring = json.load(open(Path(__file__).parent / gj))["features"][0]["geometry"]["coordinates"][0]
    lat, lon = sum(p[1] for p in ring) / len(ring), sum(p[0] for p in ring) / len(ring)
    a = requests.get("https://archive-api.open-meteo.com/v1/archive", timeout=60, params={
        "latitude": lat, "longitude": lon, "timezone": "Asia/Dubai", "start_date": "2025-01-01", "end_date": "2025-12-31",
        "daily": "et0_fao_evapotranspiration"}).json()["daily"]
    et0 = dict(zip(a["time"], a["et0_fao_evapotranspiration"]))
    crown = c["crown_cover_k0.25"]; fgc, li, kc = kc_from(crown)
    kc_lo = kc_from(c["crown_cover_k0.35"], 0.15)[2]; kc_hi = kc_from(c["crown_cover_k0.15"], 0.10)[2]
    m2 = 10000 / dens
    months = []
    for m in range(1, 13):
        days = [v for k, v in et0.items() if int(k[5:7]) == m]
        e = sum(days) / len(days)
        months.append({"month": m, "et0_mm_day": e, "etc_l_palm_day": kc * e * m2, "etc_lo": kc_lo * e * m2, "etc_hi": kc_hi * e * m2,
                       "target_l_palm_day": 1.5 * kc * e * m2})
    year = sum(et0.values())
    f = {"crown_cover": crown, "fgc": fgc, "li": li, "kc": kc, "kc_range": [kc_lo, kc_hi], "palms_per_ha": dens, "m2_per_palm": m2,
         "et0_2025_mm": year, "etc_mm_year": kc * year, "etc_kl_palm_year": kc * year * m2 / 1000,
         "etc_kl_palm_year_range": [kc_lo * year * m2 / 1000, kc_hi * year * m2 / 1000],
         "target_kl_palm_year": 1.5 * kc * year * m2 / 1000, "target_mm_week_avg": 1.5 * kc * year / 52.14, "months": months}
    res[name] = f
    lines += [f"## {name} ({dens} palms/ha, {m2:.0f} m² each)", "",
              f"Crown cover **{crown:.2f}** → FGC **{fgc:.2f}** → LI **{li:.2f}** → Kc **{kc:.2f}** (range {kc_lo:.2f}–{kc_hi:.2f})", "",
              f"2025: ET₀ {year:.0f} mm → ETc **{kc * year:.0f} mm = {f['etc_kl_palm_year']:.0f} kL per palm** "
              f"(range {f['etc_kl_palm_year_range'][0]:.0f}–{f['etc_kl_palm_year_range'][1]:.0f}); target 1.5 × ETc = {f['target_kl_palm_year']:.0f} kL per palm "
              f"= {f['target_mm_week_avg']:.1f} mm a week on average", "",
              "| Month | ET₀ mm/day | ETc L/palm/day | range | Target 1.5×ETc L/palm/day | ICBA measured (Table 3) |", "|---|---|---|---|---|---|"]
    for r in months:
        lines.append(f"| {date(2025, r['month'], 1):%b} | {r['et0_mm_day']:.1f} | **{r['etc_l_palm_day']:.0f}** | {r['etc_lo']:.0f}–{r['etc_hi']:.0f} | {r['target_l_palm_day']:.0f} | {TABLE3[r['month'] - 1]} |")
    lines.append("")
(OUT / "paper_method.json").write_text(json.dumps(res, indent=1))
(OUT / "paper_method.md").write_text("\n".join(lines))
print("\n".join(lines))
