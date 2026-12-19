# Bustan: proof of the working MVP

**Bustan works out how much water each block of a date palm farm needs, from satellite photos and weather.** The farmer draws the farm (or picks an example). Bustan then:
- counts the palms on a high-resolution photo and measures how much ground their crowns cover;
- splits the farm into 4 irrigation blocks (2 × 2) along the palm rows;
- gives each block its own amount in **litres per palm a day**, using a method measured on UAE date palm farms (Al-Muaini et al. 2019, *Agricultural Water Management* 223);
- shows the water saved over a year against giving the same amount every day.

| | |
|---|---|
| **Live app** | Being hosted now; the link will appear here. Meanwhile, watch the video or [run it locally](#4-technical-notes-how-the-code-works-and-how-to-run-it) |
| **Video of the app working** | [docs/media/bustan-demo.mp4](docs/media/bustan-demo.mp4) (82 s, recorded 19 Dec 2026, captioned) |
| **Landing page** | https://x110.github.io/bustan/ |
| **The paper** | [PAPER.md](PAPER.md): citation, DOI and what Bustan takes from it |
| **Run it yourself** | [How to run](#4-technical-notes-how-the-code-works-and-how-to-run-it) below |

---

## 1. Hardware

**There is no hardware.** Bustan's sensors are satellites:
- the high-resolution Esri World Imagery photo (about 0.5 m per pixel);
- Sentinel-2 (10 m pixels, a new photo every few days);
- the Open-Meteo weather model.

Because no device has to be installed on the farm, any date palm farm in the UAE can try it in a minute. The proof of the system working is the video and the live app.

**What the video shows** ([docs/media/bustan-demo.mp4](docs/media/bustan-demo.mp4)), on Example 1, Al Thrwania, a farm studied in the paper:

| Time | What the app shows |
|---|---|
| 0–12 s | Welcome: draw your farm or try an example |
| 12–19 s | Farm summary: 1.9 ha, 279 palms, crowns over 74% of the ground, 174 L per palm a day this week, expected saving 57.5 million litres a year (66%) |
| 19–50 s | Canopy cover layers, one at a time: palm crowns, counted palms, canopy cover from the photo, canopy cover from Sentinel-2; then the pruning card: about 0.6 ha shades 70% or more |
| 50–72 s | Irrigation: 4 blocks (2 × 2), 166 to 185 L per palm a day; tap a block; the method |
| 72–78 s | Yearly plan: December 2025 to November 2026 month by month, the same amount all year (849 L per palm a day) against Bustan (284 on average) |

Stills: [canopy cover](docs/media/canopy-cover.webp), [palm crowns](docs/media/palm-crowns.webp), [pruning](docs/media/pruning.webp), [irrigation blocks](docs/media/irrigation-blocks.webp), [yearly plan](docs/media/yearly-plan.webp).

---

## 2. How it works

### Data flow

```mermaid
flowchart LR
    U["Farmer's browser<br/>draws the farm or picks an example<br/>(farm kept in localStorage)"] -->|"farm outline (GeoJSON)<br/>+ random farm id"| S["Flask server<br/>app/server.py"]

    E["Esri World Imagery<br/>~0.5 m photo"] --> C["crown_map<br/>crown mask, palm count,<br/>planting grid, canopy cover"]
    S2["Sentinel-2 L2A<br/>Sentinel Hub / CDSE"] --> F["s2_fgc<br/>newest clear photo,<br/>faulty photos skipped,<br/>NDVI to canopy cover"]
    W["Open-Meteo<br/>forecast + ERA5 archive"] --> T["ET₀ and rain<br/>last 14 days / last 12 months"]

    S --> C
    S --> F
    S --> T
    C --> B["water_blocks<br/>2 × 2 blocks along the palm rows<br/>FGC to LI to Kc to 1.5 × ETc per block"]
    F --> B
    T --> B
    B --> R["Answers (JSON + map images)<br/>litres per palm a day per block,<br/>areas to prune,<br/>yearly plan and saving"]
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
  - `/api/waterstress`: one entry per block with `name, area_m2, palms, fgc, li, kc, litres_palm_day, m3_week, s2{…}`, plus the farm totals.
  - `/api/water-year`: month by month, the same amount all year against Bustan, plus the saving.
- **Visit log:** one JSON line per event, with the time, the random farm id, the farm chosen and the results shown. There are no names and no IP addresses.

---

## 3. Novelty: what is new, and where to see it

1. **The paper's hand measurement, automated.**
   - The study drew an ellipse around each palm crown by hand. Bustan finds every crown on the 0.5 m photo, counts the palms and detects the planting grid, with no input from the farmer.
   - Code: `crown_map` ([app/server.py:653](app/server.py#L653)) and `planting_grid` ([app/server.py:751](app/server.py#L751)).
   - See it: the **Canopy cover** tab, layers "Palm crowns" and "Counted palms".
2. **Water per block instead of one number per farm.**
   - The farm is cut 2 × 2 into 4 blocks along the palm rows, so a border never cuts through a palm. On a 2 ha farm that is about half a hectare a block, a practical size to water separately. Each block gets its own water from its own canopy.
   - Code: `water_blocks` ([app/server.py:1049](app/server.py#L1049)).
   - See it: the **Irrigation** tab; tap a block.
3. **A path from the photo to free, frequent Sentinel-2.**
   - Canopy cover from the photo was compared with Sentinel-2 NDVI on three farms (r = 0.77 on 30 m blocks, ±0.13), giving a provisional line FGC = −0.06 + 1.23 × NDVI. The chart is [demo/fgc_photo_vs_s2.png](demo/fgc_photo_vs_s2.png).
   - Bustan picks the newest clear Sentinel-2 photo of the farm and skips faulty photos. On 18 Dec 2026 one photo read about half the normal red and blue, giving the farm an NDVI of 0.78 where every other recent photo gave 0.41–0.48.
   - Code: `s2_scenes` and `s2_fgc` ([app/server.py:815](app/server.py#L815)).
4. **Where pruning could save water.**
   - The paper found farms whose crowns shade 70% of the ground or more, and suggests that pruning fronds more could lower water use without lowering the yield. Bustan maps the areas of each farm at 70% or more, over about 3 × 3 palms, and explains why and how to prune. The explanation is quoted from the study in [PAPER.md](PAPER.md).
   - See it: the **Canopy cover** tab, the "Pruning" card. Example 1 has about 0.6 ha.
5. **A yearly plan and the saving.**
   - Bustan works out the water month by month with the weather of the last 12 complete months, and compares it with giving the same amount all year, sized for the hottest week. It shows the expected saving.
   - Code: `water_year` ([app/server.py:1499](app/server.py#L1499)).
   - See it: the **Yearly plan** tab.

---

## 4. Technical notes: how the code works and how to run it

| Path | What it is |
|---|---|
| [app/server.py](app/server.py) | Flask server: farm storage per visitor, imagery and weather fetching, palm counting, the water method, the visit log |
| [app/index.html](app/index.html) | The whole web page (Leaflet map, four tabs). No build step |
| [app/requirements.txt](app/requirements.txt) | Python packages (pinned) |
| [render.yaml](render.yaml) | Hosting on Render: gunicorn, 2 GB, secrets set in the dashboard |
| [demo/run_examples.py](demo/run_examples.py) | The method on the two example farms, from the terminal |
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

**Check the numbers without a browser:** run `cd demo && python run_examples.py`. It prints the palms, canopy cover and litres per palm a day for each block of the two example farms.

**Hosted:** `gunicorn server:app --workers 1 --threads 8 --timeout 300` (see [render.yaml](render.yaml)). On a farm nobody has opened before, the first answer takes about 20 to 60 seconds while the photos download; after that it is instant.

---

## User testing

Two people tried Bustan and gave feedback.

- **Qusai, an MEP engineer**, found the idea innovative and useful for smart agriculture, especially for cutting water use and finding the real water needs of the trees. He stressed the need to validate the measurements, to understand how accurate they are, and to adapt the system to different tree types and growing conditions.
- **Ali, an architecture professional**, liked the interface, the interactive farm map and the analytics. He noted that farmers may hesitate to rely only on satellite data, and may want to check it against measurements from their own farm.

**What we learned.** Both saw value in the approach. Their feedback confirmed that the results must stay easy to understand, and pointed to two next steps:
- **Confidence in the numbers:** show how accurate the recommendations are.
- **On-farm measurements:** combine the satellite results with direct measurements on the farm, such as water meters or soil moisture sensors on a few blocks.

Neither tester is a farmer; testing with date palm farmers is still to come. During judging, the app logs which farm each visitor tries and what it answers (no names or IP addresses), so we can see how it is used.

---

## 5. What is real, and what is not

**Live, real data.** Nothing in the app is mocked:
- **High-resolution photo:** fetched live from Esri World Imagery. Its capture date is not published by Esri, so the palms on it may be a few years old.
- **Sentinel-2 photos:** fetched live through Sentinel Hub / Copernicus Data Space, with the date shown in the app.
- **Weather:** fetched live from Open-Meteo. The past 60 days and forecast drive this week's water; the ERA5 archive for the last 12 complete months (now December 2025 to November 2026) drives the yearly plan.
- **Palm counts, crown cover, blocks and water amounts:** computed by the app on each farm.

**Sample inputs:**
- **The two example farms are outlines drawn by us** on the map ([demo/farms/](demo/farms/)). Both are Al Dhafra farms named in Al-Muaini et al. (2019): Al Thrwania and Saih Al Khair. We drew their outlines on the satellite photo around the paper's coordinates, not from survey data. There is also a 22 ha farm in Liwa in that folder, used for testing.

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
