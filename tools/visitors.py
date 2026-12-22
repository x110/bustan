"""Who used Bustan and what they tried, from the hosted app's visit log.

Needs BUSTAN_URL (e.g. https://bustan.onrender.com) and BUSTAN_LOG_TOKEN (Render > bustan > Environment).
Both are read from the environment or from app/.env; the token is never printed.

    python tools/visitors.py            # download the log and summarise it
    python tools/visitors.py FILE.jsonl # summarise a log you already have

The log has no names or IP addresses: each visitor is the random id their browser made.
Times are shown in UAE time (UTC+4).
"""
import json, math, os, sys, urllib.request, urllib.parse
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SAVE = ROOT / "app" / "logs" / "render-events.jsonl"      # app/logs/ is in .gitignore
UAE = timedelta(hours=4)
NAMES = {"farm": "My farm", "water": "Irrigation", "health": "Canopy cover", "year": "Yearly plan",
         "crowns": "palm crowns", "dots": "counted palms", "fgc": "canopy cover (photo)", "s2": "canopy cover (Sentinel-2)"}
# examples by their centre (the numbering changed over time; Al Mezair'a was an example until 20 Dec)
EXAMPLES = [("Al Thrwania", 23.3607, 53.7767), ("Saih Al Khair", 23.3625, 53.7841), ("Al Mezair'a", 23.1401, 53.9805)]


def example_name(shp):
    if shp:
        for name, la, lo in EXAMPLES:
            if abs(shp[1] - la) < 0.002 and abs(shp[2] - lo) < 0.002:
                return name
    return "?"


def setting(name):
    if os.environ.get(name):
        return os.environ[name].strip()
    env = ROOT / "app" / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            k, _, v = line.strip().partition("=")
            if k.strip() == name:
                return v.strip().strip('"').strip("'")
    return ""


def download():
    url, token = setting("BUSTAN_URL").rstrip("/"), setting("BUSTAN_LOG_TOKEN")
    if not url or not token:
        sys.exit("Set BUSTAN_URL and BUSTAN_LOG_TOKEN (in app/.env or the environment).")
    req = urllib.request.Request(f"{url}/api/log?token={urllib.parse.quote(token)}")
    pw = setting("BUSTAN_PASSWORD")
    if pw:
        import base64
        req.add_header("Authorization", "Basic " + base64.b64encode(f"bustan:{pw}".encode()).decode())
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            data = r.read()
    except urllib.error.HTTPError as e:
        sys.exit(f"The app answered {e.code}. Check BUSTAN_URL and BUSTAN_LOG_TOKEN.")
    SAVE.parent.mkdir(parents=True, exist_ok=True)
    SAVE.write_bytes(data)
    print(f"Saved {len(data.splitlines())} events to {SAVE.relative_to(ROOT)}\n")
    return SAVE


def when(t):
    return (datetime.strptime(t, "%Y-%m-%dT%H:%M:%SZ") + UAE)


def hm(t, start):
    """Time of day, with the date when it is not the visit's first day."""
    d = when(t)
    return f"{d:%H:%M}" if d.date() == start.date() else f"{d:%d %b %H:%M}"


def farm_shape(fc):
    """Area in hectares and centre of the first polygon."""
    try:
        ring = next(f["geometry"]["coordinates"][0] for f in fc["features"] if f["geometry"]["type"] == "Polygon")
    except (StopIteration, KeyError, TypeError):
        return None
    lat0 = sum(p[1] for p in ring) / len(ring)
    lon0 = sum(p[0] for p in ring) / len(ring)
    kx, ky = 111320 * math.cos(math.radians(lat0)), 110540
    xy = [((p[0] - lon0) * kx, (p[1] - lat0) * ky) for p in ring]
    a = abs(sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(xy, xy[1:] + xy[:1]))) / 2
    return a / 1e4, lat0, lon0


def main():
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else download()
    events = [json.loads(l) for l in path.read_text().splitlines() if l.strip()]
    if not events:
        print("No visits yet.")
        return
    by = defaultdict(list)
    for e in events:
        by[e.get("farm_id") or "(no id)"].append(e)
    people = sorted(by.items(), key=lambda kv: kv[1][0]["t"])

    print(f"{len(people)} visitors, {len(events)} events, "
          f"{when(events[0]['t']):%d %b %H:%M} to {when(events[-1]['t']):%d %b %H:%M} (UAE time)\n")

    totals = Counter()
    for n, (fid, ev) in enumerate(people, 1):
        start, end = when(ev[0]["t"]), when(ev[-1]["t"])
        mins = (end - start).total_seconds() / 60
        print(f"Visitor {n}  ({fid[:8]})  {start:%a %d %b %H:%M} to {hm(ev[-1]["t"], start)}, {mins:.0f} min")
        tabs, layers = Counter(), Counter()
        last_result = {}
        for e in ev:
            k = e["event"]
            if k == "farm":
                src = e.get("source") or "drew a farm"
                if src == "drawn": src = "drew a farm"
                shp = farm_shape(e.get("farm") or {})
                where = f", {shp[0]:.1f} ha at {shp[1]:.4f}, {shp[2]:.4f}" if shp else ""
                if src.startswith("example-"):
                    src = f"picked example {example_name(shp)}"
                    totals["example"] += 1
                elif src in ("drew a farm", "drawn", "edited"):
                    totals["drawn"] += 1
                if src != "restored":
                    print(f"   {hm(e['t'], start)}  {src}{where}")
            elif k == "tab":
                tabs[e.get("value")] += 1
            elif k == "layer":
                layers[e.get("value")] += 1
            elif k == "result":
                last_result[e.get("api")] = e
            elif k == "error":
                print(f"   {hm(e['t'], start)}  error on {e.get('api')}: {e.get('error')}")
                totals["errors"] += 1
        if tabs:
            print("   tabs:   " + ", ".join(f"{NAMES.get(t, t)} ×{c}" for t, c in tabs.most_common()))
        if layers:
            print("   layers: " + ", ".join(f"{NAMES.get(t, t)} ×{c}" for t, c in layers.most_common()))
        r = last_result
        if "/api/crowns" in r:
            c = r["/api/crowns"]
            print(f"   saw:    {c.get('palms')} palms, crown cover {round((c.get('fgc') or 0) * 100)}%")
        if "/api/waterstress" in r:
            w = r["/api/waterstress"]
            print(f"           {round(w.get('litres_palm_day') or 0)} L per palm a day, {w.get('n_blocks')} blocks")
        if "/api/water-year" in r:
            y = r["/api/water-year"]
            print(f"           yearly saving {round(y.get('saving_pct') or 0)}% ({y.get('year')})")
        print()

    print(f"Farms: {totals['example']} examples picked, {totals['drawn']} drawn or edited. Errors: {totals['errors']}.")


if __name__ == "__main__":
    main()
