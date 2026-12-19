# Bustan: proof of the working MVP

**Bustan works out how much water each block of a date palm farm needs, from satellite photos and weather.** The farmer draws the farm (or picks an example). Bustan then:
- counts the palms on a high-resolution photo and measures how much ground their crowns cover;
- splits the farm into irrigation blocks of about half a hectare;
- gives each block its own amount in **litres per palm a day**, using a method measured on UAE date palm farms (Al-Muaini et al. 2019, *Agricultural Water Management* 223);
- shows the water saved over a year against giving the same amount every day.

| | |
|---|---|
| **Live app** | Being hosted now; the link will appear here. Meanwhile, watch the video or [run it locally](#4-technical-notes-how-the-code-works-and-how-to-run-it) |
| **Video of the app working** | [docs/media/bustan-demo.mp4](docs/media/bustan-demo.mp4) (76 s, recorded 19 Dec 2026, captioned) |
| **Landing page** | https://x110.github.io/bustan/ |
| **Run it yourself** | [How to run](#4-technical-notes-how-the-code-works-and-how-to-run-it) below |

---

## 1. Hardware

**There is no hardware.** Bustan's sensors are satellites:
- the high-resolution Esri World Imagery photo (about 0.5 m per pixel);
- Sentinel-2 (10 m pixels, a new photo every few days);
- the Open-Meteo weather model.

Because no device has to be installed on the farm, any date palm farm in the UAE can try it in a minute. The proof of the system working is the video and the live app.

**What the video shows** ([docs/media/bustan-demo.mp4](docs/media/bustan-demo.mp4)), on Example 1, Saih Al Khair, a farm studied in the paper:

| Time | What the app shows |
|---|---|
| 0–12 s | Welcome: draw your farm or try an example |
| 12–19 s | Farm summary: 2.0 ha, 242 palms, crowns over 64% of the ground, 182 L per palm a day this week, expected saving 59.3 million litres a year (69%) |
| 19–44 s | Canopy cover layers, one at a time: palm crowns, counted palms, canopy cover from the photo (with areas that might benefit from pruning), canopy cover from Sentinel-2 |
| 44–65 s | Irrigation: 4 blocks, 162 to 193 L per palm a day; one block flagged "check on the ground"; the method |
| 65–72 s | Yearly plan: 2025 month by month by four methods |

Stills: [canopy cover](docs/media/canopy-cover.webp), [palm crowns](docs/media/palm-crowns.webp), [irrigation blocks](docs/media/irrigation-blocks.webp), [yearly plan](docs/media/yearly-plan.webp).

---

## 2. How it works

### Data flow

```mermaid
flowchart LR
    U["Farmer's browser<br/>draws the farm or picks an example<br/>(farm kept in localStorage)"] -->|"farm outline (GeoJSON)<br/>+ random farm id"| S["Flask server<br/>app/server.py"]

    E["Esri World Imagery<br/>~0.5 m photo"] --> C["crown_map<br/>crown mask, palm count,<br/>planting grid, canopy cover"]
    S2["Sentinel-2 L2A<br/>Sentinel Hub / CDSE"] --> F["s2_fgc<br/>newest clear photo,<br/>faulty photos skipped,<br/>NDVI to canopy cover"]
    W["Open-Meteo<br/>forecast + ERA5 archive"] --> T["ET₀ and rain<br/>last 14 days / year 2025"]

    S --> C
    S --> F
    S --> T
    C --> B["water_blocks<br/>blocks of ~0.5 ha along the palm rows<br/>FGC to LI to Kc to 1.5 × ETc per block"]
    F --> B
    T --> B
    B --> R["Answers (JSON + map images)<br/>litres per palm a day per block,<br/>check-on-the-ground flags,<br/>yearly plan and saving"]
    R --> U
    S --> L[("Visit log<br/>events.jsonl")]
```

### The method, per irrigation block

| Step | Formula | Source |
|---|---|---|
| Crown cover | share of the block's ground under palm crowns on the 0.5 m photo | measured by Bustan |
| Canopy cover (shade), FGC | crown cover × (1 − 0.125), since about 12.5% of light passes through the fronds | paper |
| Light the palms catch, LI | 0.82 × FGC − 0.09 | paper, Fig. 6 |
| Crop coefficient, Kc | 0.95 × LI | paper |
| Palm water use, ETc | Kc × ET₀ (weather of the last 14 days) | FAO-56 |
| Irrigation | 1.5 × (ETc − rain that counts): 25% safety margin and 25% to flush salt | paper |
| Litres per palm a day | block water ÷ palms in the block | Bustan |

### How the data is structured

- **Farm:** a GeoJSON FeatureCollection with one polygon. It is stored in the visitor's browser (localStorage) and on the server under the browser's random id (`app/farms/<id>.geojson`), so people using the app at the same time never mix up farms.
- **Imagery caches:** photo tiles, Sentinel-2 images and weather are cached on disk under `app/cache/`, keyed by place and date. They are safe to delete.
- **Answers** (JSON from the server):
  - `/api/crowns`: palms, canopy cover, planting grid, map layers.
  - `/api/waterstress`: one entry per block with `name, area_m2, palms, fgc, li, kc, litres_palm_day, m3_week, s2{…}, check`, plus the farm totals.
  - `/api/water-year`: month by month for 4 methods, plus the saving.
- **Visit log:** one JSON line per event, with the time, the random farm id, the farm chosen and the results shown. There are no names and no IP addresses.

---

## 3. Novelty: what is new, and where to see it

1. **The paper's hand measurement, automated.**
   - The study drew an ellipse around each palm crown by hand. Bustan finds every crown on the 0.5 m photo, counts the palms and detects the planting grid, with no input from the farmer.
   - Code: `crown_map` ([app/server.py:653](app/server.py#L653)) and `planting_grid` ([app/server.py:753](app/server.py#L753)).
   - See it: the **Canopy cover** tab, layers "Palm crowns" and "Counted palms".
2. **Water per block instead of one number per farm.**
   - The farm is cut into blocks of about one valve zone, along the palm rows so a border never cuts through a palm. Each block gets its own water from its own canopy.
   - Code: `water_blocks` ([app/server.py:1051](app/server.py#L1051)).
   - See it: the **Irrigation** tab; tap a block.
3. **A path from the photo to free, frequent Sentinel-2.**
   - Canopy cover from the photo was compared with Sentinel-2 NDVI on three farms (r = 0.77 on 30 m blocks, ±0.13), giving a provisional line FGC = −0.06 + 1.23 × NDVI. The chart is [demo/fgc_photo_vs_s2.png](demo/fgc_photo_vs_s2.png).
   - Bustan picks the newest clear Sentinel-2 photo of the farm and skips faulty photos. On 18 Dec 2026 one photo read about half the normal red and blue, giving the farm an NDVI of 0.78 where every other recent photo gave 0.41–0.48.
   - Code: `s2_scenes` and `s2_fgc` ([app/server.py:817](app/server.py#L817)).
4. **A "check on the ground" flag.**
   - Bustan compares each block's Sentinel-2 canopy now with the same months of the last 3 years, corrected for the farm-wide change. A block whose canopy fell by more than 0.15 is flagged, because its palms may be drying, cut or heavily pruned, or the photo may be out of date.
   - See it: Example 1, Block 1.
5. **A yearly plan and the saving.**
   - Bustan works out the water month by month with last year's weather by four methods:
     - the same amount all year;
     - the FAO full-canopy formula;
     - Bustan's canopy method (the photo);
     - the same method with Sentinel-2.
   - It shows the expected saving against the same amount all year.
   - Code: `water_year` ([app/server.py:1512](app/server.py#L1512)).
   - See it: the **Yearly plan** tab.

---

## 4. Technical notes: how the code works and how to run it

| Path | What it is |
|---|---|
| [app/server.py](app/server.py) | Flask server: farm storage per visitor, imagery and weather fetching, palm counting, the water method, the visit log |
| [app/index.html](app/index.html) | The whole web page (Leaflet map, four tabs). No build step |
| [app/requirements.txt](app/requirements.txt) | Python packages (pinned) |
| [render.yaml](render.yaml) | Hosting on Render: gunicorn, 2 GB, secrets set in the dashboard |
| [demo/run_examples.py](demo/run_examples.py) | The method on the three example farms, from the terminal |
| [demo/record.py](demo/record.py), [demo/build.py](demo/build.py) | The screen recording and captions of the video |
| [demo/baseline/](demo/baseline/) | The paper's method run on the paper's farms; palm counts and crown masks |

**Run it locally** (Python 3.12 or newer; tested on 3.13):

```bash
cd app
pip install -r requirements.txt
# app/.env (never commit it):
#   SH_PROVIDER=cdse                 # or sentinelhub
#   SH_CLIENT_ID=...
#   SH_CLIENT_SECRET=...
python server.py                     # then open http://localhost:5000
```

Sentinel-2 needs Sentinel Hub or Copernicus Data Space keys. The photo and the weather need no keys.

**Check the numbers without a browser:** run `cd demo && python run_examples.py`. It prints the palms, canopy cover and litres per palm a day for each block of the three example farms.

**Hosted:** `gunicorn server:app --workers 1 --threads 8 --timeout 300` (see [render.yaml](render.yaml)). On a farm nobody has opened before, the first answer takes about 20 to 60 seconds while the photos download; after that it is instant.

---

## 5. What is real, and what is not

**Live, real data.** Nothing in the app is mocked:
- **High-resolution photo:** fetched live from Esri World Imagery. Its capture date is not published by Esri, so the palms on it may be a few years old.
- **Sentinel-2 photos:** fetched live through Sentinel Hub / Copernicus Data Space, with the date shown in the app.
- **Weather:** fetched live from Open-Meteo. The past 60 days and forecast drive this week's water; the ERA5 archive for 2025 drives the yearly plan.
- **Palm counts, crown cover, blocks and water amounts:** computed by the app on each farm.

**Sample inputs:**
- **The three example farms are outlines drawn by us** on the map ([demo/farms/](demo/farms/)). Two are farms named in Al-Muaini et al. (2019), Saih Al Khair and Al Thrwania; we drew their outlines from the satellite photo, not from survey data. The third is a 22 ha farm in Liwa.

**Not measured on the ground, and taken from the literature:**
- **The coefficients come from the paper, not from our own field work.** These are: light through the fronds 0.125; LI = 0.82 × FGC − 0.09, read from the paper's Fig. 6; Kc = 0.95 × LI; and the factor 1.5.
- **The Sentinel-2 line FGC = −0.06 + 1.23 × NDVI is provisional.** It was fitted to our own photo measurements, not to ground measurements. The app labels it "needs calibration".
- **The water amounts have not been checked against water meters or soil sensors on these farms.**
- **The saving is an estimate.** It compares the canopy method with giving the same amount every day, sized for the hottest week, which is a common practice but not one we measured. Real savings depend on each farm's current irrigation.
- **Palm counts are estimates.** Where crowns touch, palms are counted by crown area ÷ the space each palm has on the planting grid.

**Not built yet:**
- valve or controller integration;
- calibration on the ground;
- accounts and logins.

Each visitor's farm is kept only in their browser and on the server under a random id.
