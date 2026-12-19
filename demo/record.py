"""Record the Bustan demo against the real running app (BUSTAN_URL, default http://localhost:5000/).

- Uses the installed Google Chrome through Playwright (headless: no address bar).
- Never edits app code, never mocks a request. Everything on screen comes from the running app,
  and every number in a caption is read from the page at that moment.
- If BUSTAN_PASSWORD is set in app/.env it is used to sign in. It is never printed or shown.
- Writes:  raw/recording.webm and raw/timeline.json (marks, waits to cut, captions),
           shots/*.png (2x screenshots), raw/results.json (what the page showed).
Then run build.py to cut the waits, burn the captions and export bustan-demo.mp4.
"""
import json, os, re, shutil, time
from pathlib import Path
from playwright.sync_api import sync_playwright

HERE = Path(__file__).parent
RAW, SHOTS = HERE / "raw", HERE / "shots"
shutil.rmtree(RAW, ignore_errors=True); RAW.mkdir(); SHOTS.mkdir(exist_ok=True)
URL = os.environ.get("BUSTAN_URL", "http://localhost:5000/")
W, H = 1280, 720
EXAMPLE = 0          # Example 1: Al Thrwania, one of the farms in Al-Muaini et al. (2019)

pw = ""
env = HERE.parent / "app" / ".env"
if env.exists():
    for line in env.read_text().splitlines():
        k, _, v = line.strip().partition("=")
        if k.strip() == "BUSTAN_PASSWORD": pw = v.strip().strip('"').strip("'")

timeline = {"keep_from": None, "cuts": [], "captions": [], "marks": [], "notes": []}
results = {"errors": []}
t0 = None
now = lambda: round(time.monotonic() - t0, 3)


def mark(name):
    timeline["marks"].append([name, now()]); print(f"{now():7.2f}s  {name}")


cap_open = None
def caption(text):
    """Start a caption now; it ends when the next caption starts (or at end_caption)."""
    global cap_open
    end_caption()
    cap_open = [text, now()]
def end_caption():
    global cap_open
    if cap_open:
        timeline["captions"].append([cap_open[0], cap_open[1], now()]); cap_open = None


def wait_and_cut(pg, js, keep=0.5, timeout=300_000):
    """Wait for the app to finish a request. Everything after the first `keep` seconds of the wait is cut."""
    a = now()
    pg.wait_for_function(js, timeout=timeout)
    b = now()
    if b - a > keep + 0.2:
        timeline["cuts"].append([round(a + keep, 3), b])
    print(f"         waited {b - a:.1f}s")


def tiles_loaded(pg):
    pg.wait_for_function("[...document.querySelectorAll('img.leaflet-tile')].every(i => i.complete)", timeout=120_000)


def shot(pg, name):
    pg.screenshot(path=SHOTS / f"{name}.png")


def text(pg, sel):
    return " ".join(pg.inner_text(sel).split())


def first(pattern, s, default="?"):
    m = re.search(pattern, s)
    return m.group(1) if m else default


SUMMARY_DONE = "!/working it out/.test(document.getElementById('fFarmInfo').textContent)"

with sync_playwright() as p:
    browser = p.chromium.launch(channel="chrome", headless=True)
    ctx = browser.new_context(viewport={"width": W, "height": H}, device_scale_factor=2,
                              record_video_dir=str(RAW), record_video_size={"width": W, "height": H},
                              http_credentials={"username": "bustan", "password": pw} if pw else None)
    pg = ctx.new_page()
    t0 = time.monotonic()
    pg.on("pageerror", lambda e: results["errors"].append(f"page error: {e}"))
    pg.on("response", lambda r: results["errors"].append(f"HTTP {r.status} {r.url}") if r.status >= 400 and "favicon" not in r.url else None)

    # --- 1. Welcome card
    pg.goto(URL, wait_until="networkidle")
    tiles_loaded(pg); pg.wait_for_timeout(800)
    timeline["keep_from"] = now(); mark("welcome")
    caption("Bustan: how much water each block of date palms needs, from satellite photos and weather.")
    shot(pg, "1-welcome")
    pg.wait_for_timeout(4500)
    caption("Draw your farm, or try an example. This is Al Thrwania, a farm from the study our method comes from.")
    pg.wait_for_timeout(3500)
    pg.click(f'#fSetup .ex-btn[data-example="{EXAMPLE}"]')
    pg.wait_for_selector("#fTabs", state="visible")
    pg.wait_for_timeout(1500); tiles_loaded(pg)

    # --- 2. Farm summary (all four results load in the background)
    mark("farm summary")
    wait_and_cut(pg, SUMMARY_DONE)
    pg.wait_for_timeout(500)
    s = text(pg, "#fFarmInfo"); results["farm_summary"] = s
    caption(f"One summary: {first(r'Palms (\S+)', s)} palms, crowns over {first(r'Crowns cover (\d+%)', s)} of the ground, "
            f"{first(r'Water this week (\d+) L', s)} litres per palm a day this week.")
    shot(pg, "2-farm-summary")
    pg.wait_for_timeout(5500)

    # --- 3. Canopy cover: one layer at a time
    pg.click("#fTileHealth"); mark("canopy")
    wait_and_cut(pg, "document.querySelector('#hZones') && !document.querySelector('#hZones').hidden")
    pg.wait_for_timeout(1200)
    results["canopy_banner"] = text(pg, "#hBanner")
    caption("Every palm crown found on the high-resolution photo (purple).")
    shot(pg, "3-crowns")
    pg.wait_for_timeout(4500)
    pg.check('#hZones input[data-layer="dots"]'); pg.wait_for_timeout(600)
    caption(f"Each palm counted ({first(r'Palms (\S+)', s)}).")
    shot(pg, "4-palms")
    pg.wait_for_timeout(4000)
    pg.check('#hZones input[data-layer="fgc"]'); pg.wait_for_timeout(600)
    caption("Canopy cover: the share of ground the crowns shade. The darkest green is 70% or more.")
    shot(pg, "5-canopy-cover")
    pg.wait_for_timeout(5500)
    pg.check('#hZones input[data-layer="s2"]')
    wait_and_cut(pg, "/shaded, from the Sentinel-2|Could not load/.test(document.getElementById('hZones').textContent)")
    pg.wait_for_timeout(800)
    results["canopy_s2"] = text(pg, "#hZones")
    caption("The same from free Sentinel-2 photos: coarser, updated every few days, needs calibration on the ground.")
    shot(pg, "6-canopy-sentinel2")
    pg.wait_for_timeout(5500)
    pg.locator("#hPrune details.more").evaluate("e => { e.open = true; e.scrollIntoView({behavior: 'smooth', block: 'start'}); }")
    pg.wait_for_timeout(700)
    results["pruning"] = text(pg, "#hPrune")
    caption("Where crowns shade 70% or more, pruning old fronds might lower the water the palms need, as the study suggests.")
    shot(pg, "6b-pruning")
    pg.wait_for_timeout(6500)

    # --- 4. Irrigation by block
    pg.click("#fTileWater"); mark("irrigation")
    wait_and_cut(pg, "document.querySelectorAll('.blk-lbl').length > 0")
    pg.wait_for_timeout(1000)
    w = text(pg, "#wBanner"); results["irrigation_banner"] = w; results["irrigation_table"] = text(pg, "#wResult")
    nb = first(r"into (\d+) irrigation blocks", w)
    caption(f"The farm is split into {nb} irrigation blocks along the palm rows. Each gets its own water from its own canopy cover.")
    shot(pg, "7-irrigation-blocks")
    pg.wait_for_timeout(5500)
    lbl = pg.locator(".blk-lbl").first.bounding_box()
    pg.mouse.click(lbl["x"] + lbl["width"] / 2, lbl["y"] + lbl["height"] + 25)
    pg.wait_for_timeout(900)
    if pg.locator(".leaflet-popup").count():
        results["block_popup"] = text(pg, ".leaflet-popup-content")
        caption("Tap a block: litres per palm a day, the palms in it and its canopy cover.")
        shot(pg, "8-block-popup")
        pg.wait_for_timeout(5000)
    else:
        timeline["notes"].append("No popup after tapping a block.")
    pg.keyboard.press("Escape")
    pg.locator("#wResult details.more").first.evaluate("e => { e.open = true; e.scrollIntoView({behavior: 'smooth', block: 'center'}); }")
    pg.wait_for_timeout(700)
    caption("The method: crown cover → light the palms catch → crop coefficient → 1.5 × the palms' water use (Al-Muaini et al. 2019).")
    shot(pg, "9-how-worked-out")
    pg.wait_for_timeout(6000)

    # --- 5. Yearly plan
    pg.click("#fTileYear"); mark("yearly plan")
    wait_and_cut(pg, "!document.querySelector('#yTableCard').hidden")
    pg.wait_for_timeout(900)
    y = text(pg, "#yBanner"); results["year_banner"] = y; results["year_table"] = text(pg, "#yTable")
    caption(f"Month by month with the last 12 months' weather: about {first(r'save about (.+?) of water', y)} saved, "
            f"{first(r'That is (\d+%)', y)} less than one setting all year.")
    shot(pg, "10-yearly-plan")
    pg.wait_for_timeout(6500)
    end_caption()
    timeline["end"] = now(); mark("end")

    video = pg.video
    ctx.close()
    shutil.move(video.path(), RAW / "recording.webm")
    browser.close()

(RAW / "timeline.json").write_text(json.dumps(timeline, indent=1))
(RAW / "results.json").write_text(json.dumps(results, indent=1, ensure_ascii=False))
print(json.dumps(results, indent=1, ensure_ascii=False))
