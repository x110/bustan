# Bustan
 
**Know how your date palms are doing, in plain words.**
 
Draw your farm on a satellite map. Bustan then reads public satellite photos and weather data and tells you two things: where your canopy is dense or sparse, and whether your palms are getting the water they need.
 
Made for date palm farms in Liwa, Abu Dhabi.
 
---
 
## What you get
 
### 1. Your farm on the map
Search for your farm, draw its outline (or try the example farm), and see it on a labelled satellite view. Click anywhere on the map to get its coordinates.
 
The **My farm** tab shows the size of your farm, the length of its edge, its centre point and the water you give. If the outline is not right, you can draw it again from there.
 
### 2. Canopy density
The **Canopy density** tab splits your farm into three groups, compared with the rest of your own farm:
 
| Group | What it means |
| --- | --- |
| **Dense** | The thickest canopy on your farm |
| **Medium** | Close to your farm's average |
| **Sparse** | Open ground between palms: wider spacing, young palms, pruning or bare patches |
 
It is a map, not a score. A sparse area is not automatically a problem.
 
### 3. Water stress
Enter the water your farm gets in a normal week (mm per week, or m³ per week). The **Water stress** tab gives one answer:
 
| Answer | What it means |
| --- | --- |
| **Water looks enough** | Palms look stable and your farm gets about what they use |
| **Water may be short** | Palms look fine so far, but your farm gets less water than they are likely using |
| **Water may be more than needed** | Palms look stable, but your farm gets more water than they are likely using |
| **Palms are drying** | The canopy has dried compared with the 3 weeks before. The brown areas on the map show where |
| **We need more information** | Not enough clear satellite photos yet, or no irrigation entered |
 
Each answer comes with a short line on what to do. Change the irrigation value and the answer updates.
 
### 4. Explain results
Tap **Explain results** to see exactly how your answer was worked out, step by step:
 
1. **Are the palms drying?** The satellite measures how much water is in the leaves. For each 3-week period it takes the median of the clear photos and compares the latest period with the one before. A fall of 0.03 or more counts as drying.
2. **What the palms need.** ET₀ is how much water the weather would remove from a reference surface through evaporation and plant transpiration. A date palm uses about 95% of it (crop coefficient Kc = 0.95).
3. **What they received.** Your irrigation (about 90% reaches the roots) plus rain that counts, over the last 14 days.
4. **Your result.** A matrix of plant response against water balance, with your current cell highlighted.
 
You can also switch on the satellite layers behind the answer (NDVI, SAVI and NDMI).
 
---
 
## Quick start
 
You need Python 3.9 or newer and an account with Copernicus Data Space (or Sentinel Hub) to reach the public Sentinel-2 imagery.
 
1. Install the requirements:
 
   ```
   pip install -r requirements.txt
   ```
 
2. Create a file named `.env` next to `server.py`:
 
   ```
   SH_CLIENT_ID=your-client-id
   SH_CLIENT_SECRET="your-client-secret"
   SH_PROVIDER=cdse          # or sentinelhub
   ```
 
   Keep this file private. Never share it or upload it.
 
3. Start the app:
 
   ```
   python server.py
   ```
 
4. Open <http://localhost:5000>, search for your farm and draw its outline.
 
Your outline and irrigation value are saved next to the app (`farm.geojson` and `farm_settings.json`). Downloaded satellite images are kept in the `cache` folder, which is safe to delete.
 
---
 
## Where the data comes from
 
- **Satellite photos:** Sentinel-2, the public European satellite programme, through Copernicus Data Space or Sentinel Hub.
- **Weather:** Open-Meteo (ET₀, rain and temperature for your farm's location).
- **Crop coefficient:** the FAO-56 reference value for mature date palms.
 
---
 
## Good to know
 
- **Starting values, not measurements.** Kc (0.95), irrigation efficiency (90%), the drying threshold (0.03), and the short and more-than-needed limits (15% below and 30% above need) are fixed starting values. They sit at the top of the water stress section in `server.py` if you want to change them.
- **Clouds matter.** Each 3-week period needs at least 2 clear satellite photos. Without them the app says it needs more information instead of guessing.
- **Rain only counts on days with 5 mm or more.** On those days, 80% of it counts. Light showers are treated as evaporating before they reach the roots.
- **The weather comes from a model, not a rain gauge.** Storms can be patchy, so your farm's rain may differ from the news.
- **The answer is a guide.** It helps you decide where to look and when to check your irrigation. It does not replace walking the farm.
- **One farm, one user.** The app treats your farm as a single unit with the same crop, has no login, and is meant to run on your own computer.
 
---
 
## What's inside
 
| File | What it does |
| --- | --- |
| `server.py` | The small Flask server: saves your outline and irrigation, fetches satellite and weather data, and works out the answer |
| `index.html` | The whole page: the map, the farmer view and Explain results |
| `requirements.txt` | The Python packages to install |
 