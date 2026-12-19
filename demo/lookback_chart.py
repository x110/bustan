"""Chart the look-back: the palms' water need against the water reaching them, with the app's answer for each check.
Reads demo/lookback/lookback.json (from lookback.py). Writes lookback/lookback.png (2x) and a short summary."""
import json
from collections import Counter
from datetime import date
from pathlib import Path
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.dates as mdates

HERE = Path(__file__).parent / "lookback"
data = json.loads((HERE / "lookback.json").read_text())
rows = [r for r in data["rows"] if r["need_mm_14d"] is not None]
irr = data["settings"].get("irrigation_value")
x = [date.fromisoformat(r["date"]) for r in rows]
need = [r["need_mm_14d"] / 2 for r in rows]                     # 14-day totals -> mm a week
got = [r["reached_palms_mm_14d"] / 2 for r in rows]

INK, MUTED, GRID = "#191919", "#666666", "#e6e6e6"
NEED, GOT = "#f47230", "#257de0"                                 # categorical slots 2 and 1
ANSWER = {"ok": ("#2E7D4F", "Water looks enough"), "short": ("#F5B63B", "Water may be short"),
          "excess": ("#3B82C4", "More than needed"), "drying": ("#B3261E", "Palms are drying"),
          "unknown": ("#8A948D", "Need more information")}

plt.rcParams.update({"font.family": "Helvetica", "font.size": 11, "text.color": INK, "axes.labelcolor": MUTED,
                     "xtick.color": MUTED, "ytick.color": MUTED})
fig, (ax, strip) = plt.subplots(2, 1, figsize=(10, 5.4), dpi=200, sharex=True,
                                gridspec_kw={"height_ratios": [5, 0.7], "hspace": 0.08})

ax.plot(x, need, color=NEED, lw=2, label="What the palms used (Kc × ET₀ − rain)")
ax.plot(x, got, color=GOT, lw=2, label=f"What reached them ({irr:g} mm a week × 90% + rain)")
ax.fill_between(x, need, got, where=[g > n for g, n in zip(got, need)], color=GOT, alpha=0.12, lw=0, interpolate=True)
ax.fill_between(x, need, got, where=[g < n for g, n in zip(got, need)], color=NEED, alpha=0.12, lw=0, interpolate=True)
ax.set_ylabel("mm a week")
ax.set_ylim(0, max(need + got) * 1.15)
ax.grid(axis="y", color=GRID, lw=0.8); ax.set_axisbelow(True)
for s in ("top", "right", "left"): ax.spines[s].set_visible(False)
ax.spines["bottom"].set_color(GRID)
ax.tick_params(length=0)
# direct labels on the lines, where they are far apart
peak = max(range(len(need)), key=need.__getitem__)
ax.annotate(f"Used by the palms (peak {need[peak]:.0f} mm a week)", (x[peak], need[peak]), xytext=(8, 4), textcoords="offset points",
            fontsize=10, color=INK)
mid = len(x) // 5                         # summer of the first year: room between the two lines
ax.annotate("Reached the palms", (x[mid], got[mid]), xytext=(0, 6), textcoords="offset points", fontsize=10, color=INK)
rain = max(range(len(got)), key=lambda i: got[i] - need[i] if rows[i]["rain_counted_mm"] else -1)
if rows[rain]["rain_counted_mm"]:
    ax.annotate("Rain", (x[rain], got[rain]), xytext=(0, 8), textcoords="offset points", ha="center", fontsize=9.5, color=MUTED)

for xi, r in zip(x, rows):
    strip.scatter([xi], [0], s=46, color=ANSWER.get(r["state"], ANSWER["unknown"])[0], edgecolors="white", linewidths=1.5, zorder=3)
strip.set_yticks([]); strip.set_ylim(-1, 1)
for s in ("top", "right", "left", "bottom"): strip.spines[s].set_visible(False)
strip.set_ylabel("App's\nanswer", rotation=0, ha="right", va="center", labelpad=8)
strip.xaxis.set_major_locator(mdates.MonthLocator(bymonth=(1, 4, 7, 10)))
strip.xaxis.set_major_formatter(mdates.DateFormatter("%b %Y"))
strip.tick_params(length=0)
counts = Counter(r["state"] for r in rows)
handles = [plt.Line2D([], [], marker="o", ls="", color=ANSWER[k][0], markersize=7, label=f"{ANSWER[k][1]} ({counts[k]})")
           for k in ANSWER if counts.get(k)]
strip.legend(handles=handles, loc="upper center", bbox_to_anchor=(0.5, -0.55), ncol=len(handles), frameon=False, fontsize=9.5,
             handletextpad=0.2, columnspacing=1.2)

fig.suptitle(f"The palms' need triples from winter to summer. A fixed {irr:g} mm a week cannot follow it.", x=0.125, ha="left",
             fontsize=14, fontweight="bold", y=0.98)
fig.text(0.125, 0.915, f"Bustan's answer every 2 weeks for 2 years on one Liwa farm ({data['area_ha']:.1f} ha). "
         f"Reached = {irr:g} mm a week × 90% + rain; irrigation as entered, not metered.", fontsize=10, color=MUTED)
fig.savefig(HERE / "lookback.png", bbox_inches="tight", facecolor="white")

summary = {
    "checks": len(data["rows"]), "with_weather": len(rows), "answers": dict(counts),
    "need_mm_week_min": round(min(need), 1), "need_mm_week_max": round(max(need), 1),
    "reached_mm_week_typical": round(sorted(got)[len(got) // 2], 1),
    "errors": [(r["date"], r["errors"]) for r in data["rows"] if r["errors"]],
}
(HERE / "summary.json").write_text(json.dumps(summary, indent=1))
print(json.dumps(summary, indent=1))
