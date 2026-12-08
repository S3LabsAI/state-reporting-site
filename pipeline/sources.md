# Data sources and method

All inputs are public downloads; no API keys are needed. Raw files go in `pipeline/raw/` (gitignored).
`pipeline/sources.lock.json` records every file the pipeline used: URL, size, SHA-256 and fetch date.

## Running it

```bash
uv venv --python 3.12 && uv pip install -r pipeline/requirements.txt   # once
.venv/bin/python pipeline/usfs.py --state OK          # Forest Service wildfire percentiles (needs ~10 GB, once per machine)
.venv/bin/python pipeline/home_risk.py --state OK --edition 2026-10   # writes pipeline/out/ for review
.venv/bin/python pipeline/check_parity.py edition pipeline/out/ok/home-risk/2026-10 src/data/ok/home-risk/2026-10
```

`home_risk.py --publish` writes a new edition folder into `src/data/` (never over an existing one). The site
shows one edition per report: point the report config's `edition` at the new folder and delete the old one.
Edition settings (data releases and storm periods) live in `EDITIONS` at the top of `home_risk.py`.

## Home risk map

| Dataset | Release | Used for | Source |
|---|---|---|---|
| FEMA National Risk Index, census tracts | December 2025 (`NRI_VER`) | Tornado, hail, strong wind and wildfire expected annual loss rate national percentiles (`*_ALR_NPCTL`) | ArcGIS service `National_Risk_Index_Census_Tracts` |
| USDA Forest Service Wildfire Risk to Communities | 2nd edition, 2024 (RDS-2020-0016-2, RDS-2020-0060-2) | Risk to Potential Structures (60 m overview) and housing unit count, lower 48 | fs.usda.gov/rds, streamed with `remote_zip.py` |
| ACS 5-year table-based summary files | 2020-2024 | B25003 tenure, B11001 households, B19013 median household income (ZCTA, county, state) | www2.census.gov/programs-surveys/acs/summary_file |
| 2020 Census tabulation blocks (TIGER/Line) | 2020 | `HOUSING20` housing units, the weights for every average | www2.census.gov/geo/tiger/TIGER2020/TABBLOCK20 |
| 2020 ZCTA relationship files | 2020 | Block-to-ZCTA and ZCTA-to-county (land area) | www2.census.gov/geo/docs/maps-data/data/rel2020/zcta520 |
| Gazetteer counties | 2024 | County names and land area | www2.census.gov/geo/docs/maps-data/data/gazetteer |
| Cartographic boundaries | 2020 ZCTA, 2024 county (500k) | Assigning Forest Service grid cells to ZIP codes and counties | www2.census.gov/geo/tiger/GENZ2020, GENZ2024 |
| SPC tornado database | 1950-2025 | Damaging (EF1+) tornado county hits | spc.noaa.gov/wcm/data |
| NOAA NCEI Storm Events details | 1990-2025 | Hail reports 1 inch and larger | ncei.noaa.gov/pub/data/swdi/stormevents/csvfiles |
| GeoNames U.S. postal codes | current | Town name for each ZIP code | download.geonames.org/export/zip |

## Hail exposure report

`pipeline/hail_exposure.py` turns a finished hail exposure study into site data. The study's ranking
tables are committed as CSV in `pipeline/inputs/<st>-hail-exposure/<edition>/`; the Illinois October 2026
tables are Tables 3.1 (all 102 counties) and 4.1 (the 484 ZCTAs in the top 15 counties) of "Illinois hail
exposure, 2021 to 2026" (October 7, 2026), checked against the study's totals (72 / 118 / 294 ZIPs by
tier, 661,081 Tier 1 homes, 2,897,474 homes statewide). Map shapes come from `pipeline/geo.py`.

```bash
.venv/bin/python pipeline/geo.py --state IL --zips pipeline/inputs/il-hail-exposure/2026-10/zip_ranking.csv \
  --places "Chicago:-87.63,41.88" "Rockford:-89.09,42.27" "Peoria:-89.59,40.69" "Springfield:-89.65,39.80" \
  "Champaign:-88.24,40.12" "Bloomington:-88.99,40.48" "Kankakee:-87.86,41.12" "Decatur:-88.95,39.84" \
  "Quincy:-91.41,39.94" "Carbondale:-89.22,37.73" "Belleville:-89.98,38.52"
.venv/bin/python pipeline/hail_exposure.py --state IL --edition 2026-10 --publish
```

| Dataset | Release | Used for (in the study) |
|---|---|---|
| NOAA NCEI Storm Events details | 2021 to June 2026 (c20260918) | Hail reports 1 inch and larger |
| NOAA SPC filtered daily hail reports | July 1 to October 6, 2026 | Preliminary reports after Storm Events ends |
| NOAA MRMS MESH_Max_1440min | January 2, 2021 to October 7, 2026 | Radar hail swaths at 29 mm and 38 mm, per ZCTA and county |
| ACS 5-year table-based summary files | 2020-2024 | B25032 owner-occupied single-family homes, B25036 year built, B25037 median year built |
| Cartographic boundaries (500k) | 2020 state, county, ZCTA | Map shapes (`geo.py`) and county FIPS codes |
| GeoNames U.S. postal codes | current | Town name for each ZIP code |

Hail index: radar days with MESH 29 mm+ plus double weight at 38 mm+, and ground report days with a 1-inch+
report within 5 km (3 times at 1.75 inches+), each divided by its Illinois average and averaged 50/50; years
weighted 0.5 (2021-22), 1.0 (2023-24) and 2.0 (2025-26). Score: hail index × owner-occupied single-family
homes × (1 - 0.5 × share built 2010 or later). Tier 1: top 15% by score with index 2.0+; Tier 2: top 40%
with index 1.0+.

## Homeowner market brief

`pipeline/homeowner_market.py` builds the brief for any state in `BANDS` from Census tables alone. Run it
without `--publish` first: it also writes `zips.csv`, the ZIP list `geo.py` needs for the map shapes.

```bash
.venv/bin/python pipeline/homeowner_market.py --state MD --edition 2026-11
.venv/bin/python pipeline/geo.py --state MD --zips pipeline/out/md/homeowner-market/2026-11/zips.csv \
  --places "Baltimore:-76.61,39.29" "Annapolis:-76.49,38.98" "Rockville:-77.15,39.08" "Frederick:-77.41,39.41" \
  "Cumberland:-78.76,39.65" "Waldorf:-76.94,38.62" "Easton:-76.08,38.77" "Salisbury:-75.60,38.36" \
  "Hagerstown:-77.72,39.64" "Ocean City:-75.08,38.34"
.venv/bin/python pipeline/homeowner_market.py --state MD --edition 2026-11 --publish
```

| Dataset | Release | Used for |
|---|---|---|
| ACS 5-year table-based summary files | 2020-2024 | B25002 housing units, B25003 tenure, B25004 seasonal vacancy, B11001 households, B19013 median household income, B25077 median home value, B25075 home value bands (ZCTA, county, state) |
| 2020 Census tabulation blocks and ZCTA relationship files | 2020 | Which ZIP codes belong to the state, and each ZIP code's county (as in the home risk map) |
| Gazetteer counties | 2024 | County names |
| Cartographic boundaries (500k) | 2020 state, county, ZCTA | Map shapes (`geo.py`) |
| GeoNames U.S. postal codes | current | Town name for each ZIP code |

- **Value band:** set per state in `BANDS` and summed from B25075's fixed bands, so only Census band edges are possible: under $400,000 (columns 2-21) and $300,000 to $749,999 (21-23) are defined. B25075 counts owner-occupied homes, so its total equals B25003's owner count.
- **Tiers and bands:** owner-occupied rate under 40%, 40-69%, 70-89%, 90%+ of occupied homes (the actual rate, not a rank within the state); income under $60k, $60-85k, $85-110k, $110-150k, $150k+; value band share under 25%, 25-49%, 50-74%, 75%+.
- **Prime target:** owner-occupied rate 70%+, median household income at or above the state's B19013 median, 1,000+ owner-occupied homes; ranked by owner-occupied homes. Value band is not part of the screen; `meta.json` reports `primeInBand50`, the prime ZIPs with half or more of their homes in the band.
- **Seasonal market:** 20%+ of housing units vacant for seasonal, recreational or occasional use, in ZIP codes with 100+ housing units.
- **Regions:** county lists in the report config; region homeownership is owner homes over occupied homes, and region income is the household-weighted average of ZIP code medians.
- **Top codes:** the Census writes 250,001 for "$250,000 or more" income and 2,000,001 for "$2,000,000 or more" value; the site shows them as $250,000+ and $2,000,000+.

Maryland, November 2026: 477 ZIP codes, 24 counties (Baltimore City included), 122 prime target ZIPs holding
40.2% of owner-occupied homes. ZIP owner-occupied homes sum to 1,597,383 against 1,597,565 for the state. The 182-home gap comes from ZCTAs
that cross the state line, which are kept whole or left out by where most of their land is; county figures are
the Census county values and sum exactly to the state.

## Home value and size report

`pipeline/value_size.py` counts the owner-occupied homes under a value threshold and a size threshold
for every ZIP code and county in a state (headline: under $500,000 and under 2,500 square feet), and ranks
ZIP codes by that count. `.github/workflows/value-size.yml` runs it on a GitHub runner and commits the
data; edit `pipeline/value_size.trigger` on a branch to start it.

```bash
.venv/bin/python pipeline/value_size.py --state TX --edition 2026-12
.venv/bin/python pipeline/geo.py --state TX --zips pipeline/out/tx/home-value-size/2026-12/zips.csv --places ...
.venv/bin/python pipeline/value_size.py --state TX --edition 2026-12 --publish
```

| Dataset | Release | Used for |
|---|---|---|
| ACS 5-year table B25075 (value of owner-occupied homes) | 2020-2024 | Homes under $400,000, $500,000 and $750,000: exact Census counts |
| ACS 5-year table B25042 (tenure by bedrooms) | 2020-2024 | Each area's owner-occupied homes by number of bedrooms |
| ACS 5-year tables B25003, B25077 | 2020-2024 | Owner-occupied homes, median home value |
| American Housing Survey national public use file, household records | 2023, version 1.1 | Size, step one: share of homes under a value threshold that are under a size threshold, by bedrooms |
| Harris Central Appraisal District real property accounts (`Real_acct_owner.zip`) | 2026 | Size, step two, and its test: every home's market value and living area |
| Dallas Central Appraisal District data products (`DCAD2026_CURRENT.ZIP`) | 2026 | The same for Dallas County |
| Realtor.com Research monthly inventory, ZIP code history | 12 months to November 2026 | Size, step two: median square feet of homes listed for sale |
| Zillow Home Value Index, all homes, ZIP code | latest month | Check only: current typical value against the Census value |
| Census gazetteer, 2020 block relationship files, GeoNames | as for the homeowner market brief | ZIP code land, county and town name |

- **Value:** B25075 columns 2 to 22 are the homes valued under $500,000. The Census publishes value in fixed
  bands, so only some thresholds are exact.
- **Size, step one (survey):** no Census table has square footage. The American Housing Survey asks it
  (`UNITSIZE`, in bands with breaks at 1,500, 2,000, 2,500 and 3,000 square feet). From owner-occupied homes in
  the state's Census division (Texas: West South Central), weighted, the pipeline takes the share of homes
  under each value threshold that are under the matching size threshold, in four bedroom groups (0 to 2, 3, 4,
  5 or more), and applies it to each ZIP code's bedroom mix.
- **Size, step two (appraisal rolls, `parcel_check.py`):** in Harris and Dallas counties every home on the
  residential roll (state classes A1 to A4 in Harris, property class A in Dallas) with a market value and a
  living area is counted by its site ZIP code. A ZIP code is used when its home county is one of the two, it has
  500 or more owner-occupied homes, the roll holds at least 0.8 homes per owner-occupied home (so the roll covers
  the ZIP code) and 100 or more roll homes are under the value threshold. A logistic regression on those ZIP
  codes' counts fits the roll's size share to the step-one share (logit), the share of owner-occupied homes
  under the value threshold, and the log of Realtor.com's median listing square feet (listing-weighted mean of
  the monthly medians over 12 months, at least 6 months, held to the range seen in the fitted ZIP codes). A ZIP
  code with no listing figure uses the same fit without it. The fit sets the size share for every ZIP code.
- **Qualifying homes:** homes under the value threshold x the size share. County and state size shares are
  their ZIP codes' estimates added up, applied to the county's or state's own Census count.
- **The test:** fit on one county, predict the other, both ways (`meta.json`, `stats.check`). December 2026:

  | Preset | ZIP codes | Roll size share | Predicted | Median gap, points | Within 10 points | Step one alone, median gap |
  |---|---|---|---|---|---|---|
  | $500,000 and 2,500 sq ft | 191 | 84.7% | 84.8% | 3.1 | 86% | 10.1 |
  | $750,000 and 3,000 sq ft | 191 | 90.9% | 89.9% | 1.5 | 94% | 6.5 |
  | $400,000 and 2,000 sq ft | 190 | 70.8% | 70.5% | 7.6 | 64% | 16.0 |
  | $300,000 and 1,500 sq ft (not published) | 186 | 48.4% | 51.7% | 19.0 | 24% | 17.5 |

  The $300,000 preset was dropped: Dallas has far more small homes under $300,000 than Harris (72% against 39%
  under 1,500 square feet), and neither county predicts the other. The fit has only been tested in these two
  counties; Tarrant's district blocks automated downloads and the statewide parcel file has no living area.
- **Roll and estimate differ by design:** appraisal rolls cover rented homes too, at the district's 2026 market
  value; the Census counts owner-occupied homes at the owner's own estimate, 2020-2024. Roll counts are shown
  beside the estimate for the ZIP codes the rolls cover (`<st>-appraisal-roll-zips.csv`) and never replace it.
- **Ranking:** ZIP codes with at least 500 owner-occupied homes, by qualifying homes; the top 50 are flagged.
  The presets nest, so a ZIP code's count at a tighter preset is never above its count at a looser one.
- **ZIP codes:** 2020 Census ZIP Code Tabulation Areas, used as ZIP codes. PO box ZIP codes have no Census profile.

## Method details recovered from the October 2026 edition

These rules reproduce the published Oklahoma data and are written into `home_risk.py`:

- **Which ZIP codes:** ZCTAs with more than half their land area in the state.
- **ZIP code's county:** the county with the most 2020 housing units in the ZCTA; ties go to the higher county FIPS code; a ZCTA with no housing uses the county with the most land.
- **Averaging:** each hazard's tract percentile is averaged into ZIP codes and counties, weighted by 2020 block housing units; severe weather then combines tornado 40%, hail 40%, strong wind 20%.
- **Ranking:** score = (average rank - 1) / (n - 1) x 100 within the state, ties sharing the average rank. Values equal to 9 decimals count as ties. Tiers use the unrounded score: Low under 40, Moderate under 70, High under 90, Extreme 90 and up.
- **Census values:** negative summary-file codes (for example -666666666) mean "not published" and show as no data.
- **Tornado county hits:** rows for the state where `ns=1, sg=1` (whole track) or `sg=2` (state segment), magnitude 1 or more, each tornado counted once per county in `f1`-`f4`.
- **County trend labels:** expected recent count = baseline count x (statewide recent hits / statewide baseline hits); two-sided Poisson test at the 10% level; counties with no baseline events are "No clear change".
- **Forest Service percentile (`usfs.py`):** the published 60 m overviews of both Risk to Potential Structures and housing units; each cell's RPS ranked among all lower-48 housing units with homes at the same value counted as half (mid-rank); cells assigned to ZIP codes (2020 ZCTA 500k cartographic boundaries) and counties (2024) by cell center; housing-weighted mean per area.
- **Wildfire vs. U.S. homes:** the mean of the FEMA and Forest Service percentiles, or the FEMA value alone when a ZIP code has no Forest Service housing cells.
- **Prime targets:** Low or Moderate on both layers, owner-occupied share of occupied homes at least 0.70, median household income at or above the state median (ACS B19013), at least 1,000 owner-occupied homes; ranked by owner-occupied homes.

## Result for Oklahoma, October 2026

Built from the sources above and compared with the published edition (`check_parity.py edition`): all
664 ZIP codes and 77 counties match on every field except the recent-years flag (see below) and one value:
ZIP 73766's "wildfire vs. U.S. homes" is 61.497 here and rounds to 61; the original rounded to 62. Its
tier, score and every other field match.

## Known differences from the original

- The original split a few groups of ZIP codes with identical inputs by floating-point noise (for example 73551 and 73555, built from the same single tract). The pipeline treats them as ties, so seven ZIP codes' unrounded scores differ by one rank step (0.15 points); rounded scores and tiers are unchanged.
- The "tier rises on 2015-2025 storm data" flag could not be reproduced from its description. The October 2026 edition keeps its published flags. From the next edition the pipeline uses a documented method (`recent_flags` in `home_risk.py`): each county's damaging tornado and 1 inch+ hail counts against the baseline share, shrunk toward 1 with a 5-event prior, scale the tract loss rates; each tract's FEMA percentile moves by the change that makes in its national loss-rate percentile; the recomputed ZIP value is placed in the edition's ranking.

Refresh cadence: one main edition each January (after the ACS 5-year release in December and the
yearly National Risk Index update), plus an optional quarterly storm-trend update.
