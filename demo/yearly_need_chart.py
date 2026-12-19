"""Chart demo/lookback/yearly_need.json: weekly irrigation needed vs one fixed amount, and cumulative water saved.
Writes demo/lookback/yearly_need.png (2x)."""
import json
from datetime import date, timedelta
from itertools import accumulate
from pathlib import Path
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
from matplotlib.ticker import FuncFormatter

HERE = Path(__file__).parent / "lookback"
d = json.loads((HERE / "yearly_need.json").read_text())
W = d["weeks"]
x = [date.fromisoformat(w["start"]) + timedelta(days=3) for w in W]      # mid-week
need = [w["irrigation_needed_mm"] for w in W]
fixed = d["fixed_mm_week"]
m3 = d["area_ha"] * 10                                                    # mm -> m3 on this farm
cum = [v / 1000 for v in accumulate(w["saved_mm"] * m3 for w in W)]      # thousand m3

INK, MUTED, GRID = "#191919", "#666666", "#e6e6e6"
NEED, FIX = "#257de0", "#f47230"                                          # categorical slots 1 and 2
plt.rcParams.update({"font.family": "Helvetica", "font.size": 11, "text.color": INK, "axes.labelcolor": MUTED,
                     "xtick.color": MUTED, "ytick.color": MUTED})
fig, (ax, bx) = plt.subplots(2, 1, figsize=(10, 7), dpi=200, sharex=True,
                             gridspec_kw={"height_ratios": [3, 2], "hspace": 0.28})

def tidy(a):
    a.grid(axis="y", color=GRID, lw=0.8); a.set_axisbelow(True)
    for s in ("top", "right", "left"): a.spines[s].set_visible(False)
    a.spines["bottom"].set_color(GRID); a.tick_params(length=0)

ax.axhline(fixed, color=FIX, lw=2)
ax.plot(x, need, color=NEED, lw=2)
ax.fill_between(x, need, fixed, color=NEED, alpha=0.12, lw=0)
ax.set_ylim(0, fixed * 1.18); ax.set_ylabel("mm a week"); tidy(ax)
ax.set_title("Irrigation to give each week", loc="left", fontsize=11.5, fontweight="bold", pad=6)
ax.annotate(f"Fixed all year: {fixed} mm a week (enough for the hottest week)", (x[2], fixed), xytext=(0, 6),
            textcoords="offset points", fontsize=10, color=INK)
lo = min(range(len(need)), key=need.__getitem__)
ax.annotate(f"Following the palms' need ({min(need):.0f} to {max(need):.0f} mm)", (x[13], need[13]), xytext=(6, -10),
            textcoords="offset points", fontsize=10, color=INK, va="top")
r = max(range(len(W)), key=lambda i: W[i]["rain_counted_mm"])
if W[r]["rain_counted_mm"]:
    ax.annotate("Rain", (x[r], need[r]), xytext=(0, -14), textcoords="offset points", ha="center", fontsize=9.5, color=MUTED)
mid = 5
ax.text(x[mid], (need[mid] + fixed) / 2, "Water given\nbut not used", fontsize=9.5, color=MUTED, ha="center", va="center")

bx.plot(x, cum, color=NEED, lw=2)
bx.fill_between(x, 0, cum, color=NEED, alpha=0.12, lw=0)
bx.set_ylim(0, cum[-1] * 1.2); tidy(bx)
bx.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:,.0f}k" if v else "0"))
bx.set_ylabel("m³ on this farm")
bx.set_title("Water saved by following the need, adding up through the year", loc="left", fontsize=11.5, fontweight="bold", pad=6)
bx.scatter([x[-1]], [cum[-1]], s=40, color=NEED, edgecolors="white", linewidths=2, zorder=3)
pct = 100 * d["saved_m3_year"] / d["fixed_m3_year"]
bx.annotate(f"About {round(d['saved_m3_year'], -4):,.0f} m³ a year ({pct:.0f}% of the fixed amount)", (x[-1], cum[-1]),
            xytext=(-8, 8), textcoords="offset points", ha="right", fontsize=10, color=INK)
bx.xaxis.set_major_locator(mdates.MonthLocator())
bx.xaxis.set_major_formatter(mdates.DateFormatter("%b"))

fig.suptitle(f"In {d['year']} the palms needed {min(need):.0f} to {max(need):.0f} mm a week. One fixed amount wastes the difference.",
             x=0.125, ha="left", fontsize=14, fontweight="bold", y=0.985)
fig.text(0.125, 0.935, f"One Liwa farm ({d['area_ha']:.1f} ha), daily weather for {d['year']} from Open-Meteo (ERA5). "
         "Need = (0.95 × ET0 − rain that counts) ÷ 90% reaching the palms.", fontsize=9.5, color=MUTED)
fig.savefig(HERE / "yearly_need.png", bbox_inches="tight", facecolor="white")
print(HERE / "yearly_need.png")
