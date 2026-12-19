# Bustan

**How much water each block of your date palms needs, from satellite photos and weather.**

Draw your farm on the map, or try one of three example farms. Bustan then:
- counts your palms on a high-resolution satellite photo;
- measures how much ground their crowns cover;
- splits the farm into irrigation blocks of about half a hectare;
- tells you how many **litres per palm a day** each block needs this week.

It also works out a yearly plan, month by month, and the water you could save.

The method comes from field measurements on date palm farms in the UAE: Al-Muaini et al. (2019), *Agricultural Water Management* 223.

- **Judges:** start with [JUDGES.md](JUDGES.md). It has the video, the data flow, what is new and what is real.
- **Landing page:** https://x110.github.io/bustan/
- **Video:** [docs/media/bustan-demo.mp4](docs/media/bustan-demo.mp4)

---

## The four tabs

| Tab | What you see |
|---|---|
| **My farm** | Size, palms, how much ground the crowns cover, water per palm this week, expected saving a year |
| **Irrigation** | The farm in blocks of about 0.5 ha along the palm rows, each with its own litres per palm a day. Tap a block for its details. A block is flagged **check on the ground** when Sentinel-2 shows its canopy fell compared with the same months of the last 3 years |
| **Canopy cover** | One map layer at a time: palm crowns, counted palms, canopy cover from the photo (with dense areas that might benefit from pruning), canopy cover from Sentinel-2. Tap the map for the cover at a point |
| **Yearly plan (expected)** | Water month by month with last year's weather by four methods: the same amount all year, the full-canopy formula, your canopy, and Sentinel-2. Shows the expected saving |

## How the water is worked out

For each block:

1. **Crown cover:** the share of ground under palm crowns on the 0.5 m photo.
2. **Shade (FGC):** crown cover × 0.875, because about 12.5% of light passes through the fronds.
3. **Light the palms catch (LI):** 0.82 × FGC − 0.09.
4. **Crop coefficient (Kc):** 0.95 × LI.
5. **Irrigation:** 1.5 × (Kc × ET₀ − rain that counts), where ET₀ comes from the weather of the last 14 days. The extra 50% is a 25% safety margin plus 25% to flush salt.

Sentinel-2 canopy cover is shown as an alternative: it is free and updated every few days. Its NDVI-to-canopy line was fitted to our photo measurements, so it **needs calibration on the ground** before it can replace the photo.

---

## Run it

You need Python 3.12 or newer, and Sentinel Hub or Copernicus Data Space keys for Sentinel-2. The photo and the weather need no keys.

```bash
cd app
pip install -r requirements.txt
```

Create `app/.env` and keep it private:

```
SH_PROVIDER=cdse          # or sentinelhub
SH_CLIENT_ID=your-client-id
SH_CLIENT_SECRET=your-client-secret
BUSTAN_PASSWORD=          # optional: ask for a password before anything loads
```

Then run `python server.py` and open <http://localhost:5000>.

To see the numbers for the three example farms without a browser, run `cd demo && python run_examples.py`.

### Host it

[render.yaml](render.yaml) deploys the app on Render. In Render, choose **New → Blueprint** and pick this repository, then fill in the secrets. The app runs under gunicorn on a 2 GB instance, with a small disk for the visit log.

### Good to know

- **Each visitor's farm stays in their own browser.** It is sent with a random id, so people using the app at the same time never overwrite each other. Opened without an id (local use), the server uses `app/farm.geojson`.
- **The app keeps a visit log** in `app/logs/events.jsonl`: the farm chosen, tabs opened and results shown, with no names or IP addresses. The welcome card says so. Set `BUSTAN_LOG_TOKEN` to download it from `/api/log?token=...`.
- **Downloaded imagery and weather are cached** in `app/cache/`, which is safe to delete.
- **Farms up to about 150 ha** can be measured.
- **The answer is a guide.** The coefficients come from the paper, not from your farm, and the photo date is not published by Esri. It does not replace walking the farm.

## What's inside

| Path | What it does |
|---|---|
| `app/server.py` | Flask server: farm storage, imagery and weather, palm counting, the water method, the visit log |
| `app/index.html` | The whole page: map and the four tabs |
| `render.yaml` | Hosting on Render |
| `demo/` | Example farms, the analysis behind the method, `run_examples.py`, the video recording scripts |
| `docs/` | The landing page (GitHub Pages) |
