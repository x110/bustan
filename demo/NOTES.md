# Bustan demo: what was recorded

Recorded on 19 Dec 2026 with `record.py` against the running app (gunicorn, as hosted), then cut and captioned by `build.py`. Nothing was mocked or edited. Every number in a caption was read from the page at that moment. The satellite tiles and results were already cached from earlier runs, so the app answers at once in the video; on a farm nobody has opened before, the first answer takes about 20 to 60 seconds.

- `bustan-demo.mp4` (also `docs/media/bustan-demo.mp4`): 76 s, 1280×720, H.264
- `shots/`: 2x stills of each step (not in git; the landing page uses webp copies in `docs/media/`)

| Time | Screen | What the app showed |
|---|---|---|
| 0–12 s | Welcome card | Draw your farm or try an example; Example 1 (Saih Al Khair) chosen |
| 12–19 s | **My farm** summary | 2.0 ha, 242 palms, crowns over 64% of the ground, 182 L per palm a day this week, expected saving 59.3 million litres (69%) |
| 19–44 s | **Canopy cover** layers, one at a time | Palm crowns (purple), counted palms, canopy cover from the photo with areas that might benefit from pruning, canopy cover from Sentinel-2 |
| 44–65 s | **Irrigation** | 4 blocks; 162 to 193 L per palm a day; Block 1 flagged "check on the ground"; the method opened |
| 65–72 s | **Yearly plan (expected)** | 2025 month by month: same all year 968, full canopy 599, your canopy 297 L per palm a day on average |
| 72–76 s | End card | "Bustan: water for every block of date palms, from satellite photos." |

To record again: start the app, then `.venv/bin/python record.py && .venv/bin/python build.py` (set `BUSTAN_URL` if the app is not on localhost:5000).
