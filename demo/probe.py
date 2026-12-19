"""Dry run: open the real app, visit each tab, save API responses and test screenshots.
Nothing here changes app code. Irrigation is not changed in this script."""
import json, sys, time
from pathlib import Path
from playwright.sync_api import sync_playwright

OUT = Path(__file__).parent / "probe"
OUT.mkdir(exist_ok=True)
URL = "http://localhost:5000/"

with sync_playwright() as p:
    b = p.chromium.launch(channel="chrome", headless=True)
    pg = b.new_page(viewport={"width": 1280, "height": 720})
    api = {}
    def on_resp(r):
        if "/api/" in r.url and "png" not in r.url:
            try:
                api.setdefault(r.url.split("/api/")[1].split("?")[0], []).append({"url": r.url, "status": r.status, "body": r.json()})
            except Exception as e:
                api.setdefault("_errors", []).append(f"{r.url}: {e}")
    pg.on("response", on_resp)
    pg.on("console", lambda m: m.type in ("error", "warning") and print("console:", m.type, m.text))
    pg.on("requestfinished", lambda r: None)
    pg.on("response", lambda r: r.status >= 400 and print("HTTP", r.status, r.url))
    pg.on("pageerror", lambda e: print("pageerror:", e))
    pg.goto(URL, wait_until="networkidle")
    pg.wait_for_timeout(2000)
    pg.screenshot(path=OUT / "0_open.png")
    print("fUpdated:", pg.text_content("#fUpdated"))
    pg.click("#fExample")
    pg.wait_for_selector("#fTabs", state="visible")
    pg.wait_for_timeout(3000)
    pg.screenshot(path=OUT / "1_farm.png")
    for tab in ["fTileFarm", "fTileHealth", "fTileWater"]:
        pg.click(f"#{tab}")
        t0 = time.time()
        if tab == "fTileHealth":
            pg.wait_for_function("!document.querySelector('#hBanner').textContent.includes('Measuring')", timeout=240000)
        if tab == "fTileWater":
            pg.wait_for_function("!document.querySelector('#wBanner').textContent.includes('Checking')", timeout=240000)
        pg.wait_for_timeout(2500)
        print(tab, f"{time.time()-t0:.1f}s", "| fUpdated:", pg.text_content("#fUpdated"))
        pg.screenshot(path=OUT / f"{tab}.png")
        for sel in ["#fFarmInfo", "#hBanner", "#hZones", "#wBanner", "#wResult"]:
            if pg.is_visible(sel):
                print("  ", sel, "=>", " ".join(pg.inner_text(sel).split()))
    pg.click("#fAdv")
    pg.wait_for_timeout(1500)
    pg.screenshot(path=OUT / "explain.png")
    print("explain:", " ".join(pg.inner_text("#wdBody").split())[:3000])
    (OUT / "api.json").write_text(json.dumps(api, indent=1, default=str)[:2_000_000])
    b.close()
