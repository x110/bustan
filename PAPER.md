# The paper behind Bustan's method

**Al-Muaini, A., Green, S., Abou Dahr, W.A., Kennedy, L., Kemp, P., Dawoud, M., Clothier, B. (2019).** Water use and irrigation requirements for date palms on commercial farms in the hyper-arid United Arab Emirates. *Agricultural Water Management* 223, 105702.
**DOI:** https://doi.org/10.1016/j.agwat.2019.105702

The PDF is © 2019 Elsevier B.V., all rights reserved, so it is not in this public repository. Read it through the DOI link (a subscription or a library may be needed). If you keep a local copy, put it in `papers/`, which git ignores.

## What the study did

The authors measured date palm water use with sap flow and light interception at the ICBA research station near Dubai. They also measured the light the canopy catches on 10 commercial farms with a light-stick. Five of those farms are in Al Dhafra, among them Saih Al Khair, Al Mezair'a, Al Hasan and Al Thrwania (Table 1). They linked the light caught to the fraction of ground covered by the crowns (FGC), which they measured by drawing ellipses around crowns on high-resolution satellite images.

## What Bustan takes from it

| In Bustan | From the paper |
|---|---|
| Shade (FGC) = crown cover × (1 − 0.125) | Light passes through the fronds; the paper uses 10–15% |
| LI = 0.82 × FGC − 0.09 | The line through the paper's Fig. 6, read from the figure |
| Kc = 0.95 × LI | Crop coefficient against light interception |
| Irrigation = 1.5 × ETc | "irrigation should be at 1.5 x ETc to account for a 25% factor-of-safety, and a 25% salt-leaching fraction" |
| Pruning where FGC ≥ 0.7 | "Some farms have very dense canopies such that the FGC is upwards of 0.7, and LI is greater than 0.5. We consider that more aggressive pruning of the fronds could reduce the LI and FGC, and thereby reduce ETc without compromising date yields." |
| Example farms | Al Thrwania (Farm 5), Al Mezair'a (Farm 3) and Saih Al Khair (Farm 1), at the coordinates in Table 1. **We drew the outlines ourselves** on the satellite photo; the paper gives no outlines |

## What Bustan does differently

- **Crowns found automatically.** The paper drew crown ellipses by hand. Bustan finds the crowns on a 0.5 m photo itself, counts the palms and measures the cover per irrigation block.
- **Its own weather.** Bustan uses Open-Meteo ET₀ and rain for each farm, for the last 14 days and for 2025, not the paper's weather station data.
- **A Sentinel-2 alternative.** Bustan adds canopy cover from Sentinel-2 NDVI, with a provisional line fitted to its own photo measurements. It is not from the paper, and needs calibration on the ground.
