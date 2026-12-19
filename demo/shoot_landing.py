import sys
from pathlib import Path
from playwright.sync_api import sync_playwright
page = Path(__file__).resolve().parent.parent / "docs" / "index.html"
with sync_playwright() as p:
    b = p.chromium.launch(channel="chrome", headless=True)
    for w, name in [(1280, "desktop"), (390, "mobile")]:
        pg = b.new_page(viewport={"width": w, "height": 800})
        errs = []; pg.on("pageerror", lambda e: errs.append(str(e))); pg.on("requestfailed", lambda r: errs.append("failed " + r.url))
        pg.goto(page.as_uri(), wait_until="networkidle"); pg.wait_for_timeout(800)
        pg.screenshot(path=str(Path(sys.argv[1]) / f"landing-{name}.png"), full_page=True)
        print(name, "errors:", errs, "video ready:", pg.evaluate("document.querySelector('video').readyState"))
    b.close()
