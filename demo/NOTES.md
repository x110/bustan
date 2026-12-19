# Bustan demo: what was recorded

Recorded on 19 Dec 2026 with `record.py` against the running app (gunicorn, as hosted), then cut and captioned by `build.py`. Nothing was mocked or edited. Every number in a caption was read from the page at that moment. The satellite tiles and results were already cached from earlier runs, so the app answers at once in the video; on a farm nobody has opened before, the first answer takes about 20 to 60 seconds.

- `bustan-demo.mp4` (also `docs/media/bustan-demo.mp4`): 82 s, 1280×720, H.264
- `shots/`: 2x stills of each step (not in git; the landing page uses webp copies in `docs/media/`)

| Time | Screen | What the app showed |
|---|---|---|
| 0–12 s | Welcome card | Draw your farm or try an example; Example 1 (Al Thrwania) chosen |
| 12–19 s | **My farm** summary | 1.9 ha, 279 palms, crowns over 74% of the ground, 174 L per palm a day this week, expected saving 57.5 million litres (66%) |
| 19–50 s | **Canopy cover** layers, one at a time, then **Pruning** | Palm crowns, counted palms, canopy cover from the photo, canopy cover from Sentinel-2; about 0.6 ha (34% of the planted area) shades 70% or more |
| 50–72 s | **Irrigation** | 16 blocks (4 × 4), 135 to 210 L per palm a day; a block tapped; the method opened |
| 72–78 s | **Yearly plan (expected)** | Dec 2025 to Nov 2026 month by month: same all year 849, Bustan 284 L per palm a day on average |
| 78–82 s | End card | "Bustan: water for every block of date palms, from satellite photos." |

To record again: start the app, then `.venv/bin/python record.py && .venv/bin/python build.py` (set `BUSTAN_URL` if the app is not on localhost:5000).
