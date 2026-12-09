"""Build Home Value and Size Targeting data (ZIP codes and counties) for one state from public sources.

Usage:
  .venv/bin/python pipeline/value_size.py --state TX --edition 2026-12
  .venv/bin/python pipeline/value_size.py --state TX --edition 2026-12 --publish

Writes attrs.json, meta.json, zips.csv (the ZIP list for geo.py) and the ranked list to
pipeline/out/<st>/home-value-size/<edition>/ for review, or attrs.json, meta.json and the ranked list
(<st>-home-value-size-zips.csv) to src/data/<st>/home-value-size/<edition>/ with --publish (never over an
existing folder). Metro figures use the `regions` in src/_data/reports/<st>-home-value-size.json.

The question the report answers: where are the owner-occupied homes valued under $500,000 that are also
under 2,500 square feet? (Other thresholds are built as presets, see SCENARIOS.)

Method (see pipeline/sources.md):
- Which ZIP codes, and each ZIP code's county: as in home_risk.py.
- Value: ACS 5-year table B25075, the count of owner-occupied homes in fixed value bands, so "under $500,000"
  is an exact Census count, not an estimate from a median.
- Size: the Census does not ask square footage, so the size share is modeled in two steps.
  1. Survey step. The American Housing Survey (AHS) asks square footage. From AHS owner-occupied homes in the
     state's Census division we take, for each bedroom count, the share of homes under the value threshold that
     are also under the size threshold. Each ZIP code's own bedroom mix (ACS B25042) gives its survey size share.
  2. Appraisal-roll step. County appraisal rolls hold every home's value and living area. In the counties whose
     rolls are public (parcel_check.py) the roll's size share is fitted, ZIP code by ZIP code, to three public
     figures every ZIP code has: the survey size share, the share of homes under the value threshold, and
     Realtor.com's median listing square feet. That fit is applied statewide. It is tested by fitting on each
     county and predicting the other (meta.json stats.check).
  Qualifying homes = homes under the value threshold x the size share. This is a modeled estimate and is
  labeled as one everywhere. County and state size shares are the ZIP code estimates added up.
- Rank: by qualifying homes, among ZIP codes with at least MIN_OWNER owner-occupied homes.
- Homeowners and income, shown beside the estimate as filters, not used in it: the owner-occupied and
  renter-occupied shares of occupied homes (ACS B25003) and median household income (ACS B19013), in the same
  tiers as the Maryland Homeowner Market Brief. A ZIP code is an owner-heavy, above-median market when 70%+ of its
  occupied homes are owner-occupied and its median household income is at or above the state's.
- Market check shown beside the estimate, not used in it: the Zillow Home Value Index (latest month).
"""
import argparse
import csv
import io
import math
import sys
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import parcel_check
import sources
from common import ROOT, load_config, pct1, write_json
from home_risk import acs_values, county_names, half_up, housing_weights, place_names, zcta_land

# Settings for each edition. A new edition adds an entry; old entries stay so editions can be rebuilt.
EDITIONS = {
    "2026-12": {"acs_year": 2024, "gazetteer_year": 2024, "ahs_year": 2023, "ahs_version": "1.1",
                "listing_months": ("202512", "202611"), "parcel_year": 2026},
}
# Census division of each state the report is built for (AHS DIVISION code, name).
DIVISIONS = {"TX": ("7", "West South Central (Texas, Oklahoma, Arkansas, Louisiana)")}

# B25075 columns are fixed bands: the last column under each value threshold (in $000).
VALUE_COLS = {300: 20, 400: 21, 500: 22, 750: 23}
# AHS UNITSIZE codes are fixed bands: the last code under each size threshold (in square feet).
SIZE_CODES = {1500: 4, 2000: 5, 2500: 6, 3000: 7}
# (key, value threshold in $000, size threshold in sq ft). The first is the report's headline question.
# $300,000 with 1,500 sq ft was tested for the 2026-12 edition and left out: fitted on one appraisal roll it
# missed the other county's size share by 19 points in the median ZIP code (see pipeline/sources.md).
SCENARIOS = [("base", 500, 2500), ("s400", 400, 2000), ("s750", 750, 3000)]
# Bedroom groups: ACS B25042 owner-occupied columns in each (3 none, 4 one, 5 two, 6 three, 7 four, 8 five+).
BEDROOMS = {"b2": (3, 4, 5), "b3": (6,), "b4": (7,), "b5": (8,)}
BEDROOM_LABELS = {"b2": "2 or fewer bedrooms", "b3": "3 bedrooms", "b4": "4 bedrooms", "b5": "5 or more bedrooms"}

MIN_OWNER = 500                           # ZIP codes with fewer owner-occupied homes are mapped but not ranked
TOP = 50                                  # the target list
QUAL_CUTS = (500, 2000, 5000, 10000)      # qualifying homes: under 500, 500-1,999, 2,000-4,999, 5,000-9,999, 10,000+
COUNTY_QUAL_CUTS = (2000, 10000, 50000, 200000)   # the same layer for counties
SHARE_CUTS = (25, 50, 75)                 # shares: under 25, 25-49, 50-74, 75+
SIZE_CUTS = (70, 85, 95)                  # size share of homes under the value threshold: under 70, 70-84, 85-94, 95+
OWN_CUTS = (40, 70, 90)                   # owner-occupied rate tiers: under 40, 40-69, 70-89, 90+
INCOME_CUTS = (60_000, 85_000, 110_000, 150_000)  # income bands as in the Maryland and California briefs
OWNER_MARKET = 70                         # owner-heavy: owner-occupied rate at or above this (with income >= state median)
ZHVI_GAP = 500_000                        # flag ZIPs whose Zillow value is at or above the headline threshold
COVER = 0.8                               # appraisal-roll ZIP codes: the roll holds at least this many homes per owner-occupied home
ROLL_UNDER_MIN = 100                      # and at least this many homes under the value threshold
CAL_MIN = 30                              # fewest appraisal-roll ZIP codes the fit will run on
LIST_MONTHS_MIN = 6                       # months of listings needed to use a ZIP code's median listing size


def band(value, cuts):
    return -1 if value is None else sum(value >= c for c in cuts)


def label(key):
    v, s = next((v, s) for k, v, s in SCENARIOS if k == key)
    return f"${v}K / {s:,} sq ft"


# ---------- size model (American Housing Survey) ----------

def bedroom_group(n):
    return "b2" if n <= 2 else "b3" if n == 3 else "b4" if n == 4 else "b5"


def size_model(path, division, metros=()):
    """Share of owner-occupied homes under each value threshold that are also under the size threshold,
    by bedroom group, from AHS household records in one Census division (weighted)."""
    z = zipfile.ZipFile(path)
    name = next(n for n in z.namelist() if "household" in n.lower() and n.lower().endswith(".csv"))
    num = {k: Counter() for k, _, _ in SCENARIOS}
    den = {k: Counter() for k, _, _ in SCENARIOS}
    cells = {k: Counter() for k, _, _ in SCENARIOS}
    m_num = {k: 0.0 for k, _, _ in SCENARIOS}
    m_den = {k: 0.0 for k, _, _ in SCENARIOS}
    homes = under = 0.0
    used = 0
    with z.open(name) as f:
        rd = csv.reader(io.TextIOWrapper(f, encoding="latin1", newline=""))
        hdr = [h.strip("'\" ") for h in next(rd)]
        col = {h: hdr.index(h) for h in ("TENURE", "DIVISION", "UNITSIZE", "BEDROOMS", "MARKETVAL", "WEIGHT", "OMB13CBSA")}
        for row in rd:
            get = lambda k: row[col[k]].strip("'\" ")
            if get("TENURE") != "1" or get("DIVISION").lstrip("0") != division:
                continue
            try:
                size, beds, value, w = int(get("UNITSIZE")), int(get("BEDROOMS")), float(get("MARKETVAL")), float(get("WEIGHT"))
            except ValueError:
                continue
            if size < 1 or beds < 0 or value <= 0 or w <= 0:      # negative codes: not reported or not applicable
                continue
            used += 1
            g = bedroom_group(beds)
            homes += w
            under += w * (size <= SIZE_CODES[2500])
            for k, v, s in SCENARIOS:
                if value < v * 1000:
                    ok = size <= SIZE_CODES[s]
                    den[k][g] += w
                    num[k][g] += w * ok
                    cells[k][g] += 1
                    if get("OMB13CBSA") in metros:
                        m_den[k] += w
                        m_num[k] += w * ok
    model = {k: {g: num[k][g] / den[k][g] for g in BEDROOMS} for k, _, _ in SCENARIOS}
    info = {
        "records": used,
        "cells": {k: dict(cells[k]) for k in cells},
        "allHomesUnder2500": round(under / homes * 100, 1),
        "overall": {k: round(sum(num[k].values()) / sum(den[k].values()) * 100, 1) for k in num},
        "metros": {k: round(m_num[k] / m_den[k] * 100, 1) if m_den[k] else None for k in m_num},
    }
    return model, info


# ---------- market checks (not used in the estimate) ----------

def listing_sqft(path, months):
    """Listing-weighted average of Realtor.com's monthly median listing square feet, per ZIP code."""
    lo, hi = months
    num, den, n = Counter(), Counter(), Counter()
    with open(path, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            m = r["month_date_yyyymm"]
            if not (lo <= m <= hi):
                continue
            try:
                sq, cnt = float(r["median_square_feet"]), float(r["active_listing_count"])
            except ValueError:
                continue
            if sq <= 0 or cnt <= 0:
                continue
            z = r["postal_code"].zfill(5)
            num[z] += sq * cnt
            den[z] += cnt
            n[z] += 1
    return {z: {"sqft": round(num[z] / den[z]), "months": n[z], "listings": round(den[z] / n[z])} for z in den}


def zillow_values(path):
    """Latest Zillow Home Value Index per ZIP code, and the month it is for."""
    out, month = {}, None
    with open(path, encoding="utf-8") as f:
        rd = csv.reader(f)
        hdr = next(rd)
        zi = hdr.index("RegionName")
        month = hdr[-1]
        for row in rd:
            if row[-1]:
                out[row[zi].zfill(5)] = round(float(row[-1]))
    return out, month


# ---------- build ----------

def build(state, edition):
    settings = EDITIONS[edition]
    fips = sources.STATES[state][0]
    division, division_name = DIVISIONS[state]
    by_zip, _ = housing_weights(fips)
    land, land_total = zcta_land(fips)
    counties = county_names(fips, settings["gazetteer_year"])
    zips = sorted(z for z in land if land_total[z] and sum(land[z].values()) / land_total[z] > 0.5)

    def home_county(z):
        hu = Counter()
        for tr, w in by_zip.get(z, {}).items():
            hu[tr[:5]] += w
        if sum(hu.values()):
            return max(hu, key=lambda c: (hu[c], c))
        return max(land[z], key=land[z].get)

    try:
        regions = load_config(f"{state.lower()}-home-value-size").get("regions", [])
    except FileNotFoundError:
        regions = []
    region_of = {c: r for r in regions for c in r["counties"]}
    metros = tuple(c for r in regions for c in r.get("cbsa", []))

    model, model_info = size_model(sources.ahs_national(settings["ahs_year"], settings["ahs_version"]), division, metros)
    listings = listing_sqft(sources.realtor_zip_history(state, settings["listing_months"][0]), settings["listing_months"])
    zhvi, zhvi_month = zillow_values(sources.zillow_zhvi_zip(state))

    year = settings["acs_year"]
    geo_ids = {f"860Z200US{z}" for z in zips} | {f"0500000US{c}" for c in counties} | {f"0400000US{fips}"}
    acs = defaultdict(dict)
    for table in ("b19013", "b25003", "b25042", "b25075", "b25077"):
        for g, rec in acs_values(sources.acs_table(table, year), geo_ids).items():
            acs[g].update(rec)
    st = acs[f"0400000US{fips}"]
    state_income = st["B19013_E001"]

    def homes(g):
        a = acs.get(g, {})
        occupied, owned = a.get("B25003_E001"), a.get("B25003_E002")
        beds_total = a.get("B25042_E002")
        income = a.get("B19013_E001")
        rec = {"ownerHomes": owned, "occupied": occupied,
               "ownerRate": half_up(owned / occupied * 100) if occupied else None,
               "renterRate": half_up((occupied - owned) / occupied * 100) if occupied else None,
               "homeValue": a.get("B25077_E001"), "income": income}
        rec.update({"ownTier": band(rec["ownerRate"], OWN_CUTS) if occupied else -1,
                    "incomeBand": band(income, INCOME_CUTS),
                    "ownerMarket": int(bool(occupied) and owned / occupied * 100 >= OWNER_MARKET
                                       and income is not None and income >= state_income)})
        mix = None
        if owned and beds_total:
            mix = {g2: sum(a.get(f"B25042_E{i:03d}") or 0 for i in cols) / beds_total for g2, cols in BEDROOMS.items()}
        for key, v, s in SCENARIOS:
            under = sum(a.get(f"B25075_E{i:03d}") or 0 for i in range(2, VALUE_COLS[v] + 1)) if owned else None
            share = sum(mix[g2] * model[key][g2] for g2 in BEDROOMS) if mix else None
            p = "" if key == "base" else key[1:]
            rec.update({f"under{p}": under, f"_survey{p}": share, f"_size{p}": share})
        rec["bigShare"] = half_up((mix["b4"] + mix["b5"]) * 100) if mix else None
        return rec

    def finish(rec, cuts=QUAL_CUTS):
        """Qualifying homes, shares and map tiers from the homes under each value threshold and the size shares."""
        owned = rec["ownerHomes"]
        for key, _, _ in SCENARIOS:
            p = "" if key == "base" else key[1:]
            under, share = rec[f"under{p}"], rec[f"_size{p}"]
            qual = under * share if under is not None and share is not None else None
            rec.update({f"_qual{p}": qual, f"qual{p}": half_up(qual) if qual is not None else None})
        rec.update({
            "underShare": half_up(rec["under"] / owned * 100) if owned else None,
            "sizeShare": half_up(rec["_size"] * 100) if rec["_size"] is not None else None,
            "qualShare": half_up(rec["_qual"] / owned * 100) if owned and rec["_qual"] is not None else None,
        })
        rec.update({"qualTier": band(rec["qual"], cuts), "shareTier": band(rec["qualShare"], SHARE_CUTS),
                    "valueTier": band(rec["underShare"], SHARE_CUTS), "sizeTier": band(rec["sizeShare"], SIZE_CUTS)})
        return rec

    names = place_names(set(zips))
    zip_recs = []
    for z in zips:
        h = homes(f"860Z200US{z}")
        c = home_county(z)
        cname = counties[c]["name"]
        clabel = cname + " County"
        lst = listings.get(z)
        notes = []
        if h["ownerHomes"] and h["ownerHomes"] < MIN_OWNER:
            notes.append(f"Fewer than {MIN_OWNER} owner-occupied homes: mapped but not ranked")
        if h["homeValue"] == 2000001:
            notes.append("Census top-codes median home value at $2,000,000 or more")
        if h["income"] is None and h["occupied"]:
            notes.append("ACS median household income not published (sample too small)")
        if h["income"] == 250001:
            notes.append("Census top-codes median household income at $250,000 or more")
        if zhvi.get(z) and zhvi[z] >= ZHVI_GAP and h["ownerHomes"] and h["under"] >= 0.5 * h["ownerHomes"]:
            notes.append("Zillow's current typical value is $500,000 or more: check before targeting")
        rec = {"id": z, "name": names.get(z) or clabel, "county": cname, "countyLabel": clabel, "countyFips": c,
               "metro": region_of[cname]["label"] if cname in region_of else f"Rest of {sources.STATES[state][1].title()}"}
        rec.update(h)
        if lst and lst["months"] < LIST_MONTHS_MIN:
            lst = None
        rec.update({"listSqft": lst["sqft"] if lst else None, "listMonths": lst["months"] if lst else None,
                    "zhvi": zhvi.get(z), "rank": None, "top": 0, "note": "; ".join(notes) or None})
        zip_recs.append(rec)

    # ---------- appraisal-roll step: fit the size share to the rolls, apply it to every ZIP code ----------
    parcels, parcel_info = parcel_check.counts(state, settings["parcel_year"], SCENARIOS)
    roll_counties = {d["county"] for d in parcel_info}
    covered = {r["id"]: parcels[r["id"]] for r in zip_recs
               if r["county"] in roll_counties and r["id"] in parcels and r["ownerHomes"]
               and parcels[r["id"]]["homes"] >= COVER * r["ownerHomes"]}
    fits = calibrate(zip_recs, covered)
    nested = 0
    for r in zip_recs:
        for key, _, _ in SCENARIOS:
            p = "" if key == "base" else key[1:]
            if key in fits and r[f"_survey{p}"] is not None and r[f"under{p}"] is not None:
                r[f"_size{p}"] = fits[key]["predict"](r, p)
        # The presets nest (a home under $400,000 and 2,000 sq ft is also under $500,000 and 2,500), so the
        # counts must too. Each preset is fitted on its own; lift any count that falls below the preset under it.
        floor = 0
        for key, _, _ in sorted(SCENARIOS, key=lambda x: x[1]):
            p = "" if key == "base" else key[1:]
            under, share = r[f"under{p}"], r[f"_size{p}"]
            if under and share is not None:
                if under * share < floor:
                    r[f"_size{p}"] = floor / under
                    nested += 1
                floor = under * r[f"_size{p}"]
        finish(r)
    print(f"size model: {len(fits)} presets fitted to the appraisal rolls; {nested} ZIP code counts lifted to keep presets nested")

    ranked = [r for r in zip_recs if (r["ownerHomes"] or 0) >= MIN_OWNER and r["qual"] is not None]
    for key, _, _ in SCENARIOS:
        p = "" if key == "base" else key[1:]
        for i, r in enumerate(sorted(ranked, key=lambda r: (-r[f"_qual{p}"], r["id"])), 1):
            r[f"rank{p}"] = i
    for r in zip_recs:
        for key, _, _ in SCENARIOS[1:]:
            r.setdefault(f"rank{key[1:]}", None)
        r["top"] = int(r["rank"] is not None and r["rank"] <= TOP)

    def from_zips(rec, members):
        """An area's size share: its ZIP code estimates added up (the survey share if it has no ZIP codes)."""
        for key, _, _ in SCENARIOS:
            p = "" if key == "base" else key[1:]
            use = [r for r in members if r[f"_qual{p}"] is not None and r[f"under{p}"]]
            under = sum(r[f"under{p}"] for r in use)
            if under and rec[f"under{p}"] is not None:
                rec[f"_size{p}"] = sum(r[f"_qual{p}"] for r in use) / under
        return rec

    county_recs = []
    for c in sorted(counties):
        cname = counties[c]["name"]
        mine = [r for r in zip_recs if r["countyFips"] == c]
        rec = {"id": c, "name": cname, "label": cname + " County",
               "region": region_of[cname]["label"] if cname in region_of else f"Rest of {sources.STATES[state][1].title()}"}
        rec.update(finish(from_zips(homes(f"0500000US{c}"), mine), COUNTY_QUAL_CUTS))
        rec.update({"topHomes": sum(r["qual"] or 0 for r in mine if r["top"]), "topZips": sum(r["top"] for r in mine),
                    "zipQual": sum(r["qual"] or 0 for r in mine), "rank": None})
        county_recs.append(rec)
    for i, r in enumerate(sorted((r for r in county_recs if r["qual"] is not None), key=lambda r: (-r["_qual"], r["id"])), 1):
        r["rank"] = i

    check, roll_rows = parcel_compare(zip_recs, covered, parcel_info, fits)

    # ---------- headline figures ----------
    sth = finish(from_zips(homes(f"0400000US{fips}"), zip_recs))
    zip_qual = sum(r["qual"] or 0 for r in zip_recs)
    top = sorted((r for r in zip_recs if r["top"]), key=lambda r: r["rank"])
    top_homes = sum(r["qual"] for r in top)
    with_list = [r for r in ranked if r["listSqft"]]
    stats = {
        "zips": len(zip_recs), "rankedZips": len(ranked), "counties": len(county_recs), "minOwner": MIN_OWNER, "top": TOP,
        "ownerHomes": st["B25003_E002"], "ownRate": pct1(st["B25003_E002"], st["B25003_E001"]),
        "stateHomeValue": st["B25077_E001"],
        "stateIncome": state_income, "renterRate": pct1(st["B25003_E003"], st["B25003_E001"]),
        "incomeZips": sum(1 for r in ranked if r["income"] is not None),
        "ownerMarketZips": sum(r["ownerMarket"] for r in ranked),
        "ownerMarketQual": sum(r["qual"] for r in ranked if r["ownerMarket"]),
        "topOwn70": sum(1 for r in top if (r["ownerRate"] or 0) >= OWNER_MARKET),
        "topIncomeAbove": sum(1 for r in top if r["income"] is not None and r["income"] >= state_income),
        "topOwnerMarket": sum(r["ownerMarket"] for r in top),
        "under": sth["under"], "underShare": pct1(sth["under"], st["B25003_E002"]),
        "qual": sth["qual"], "qualShare": pct1(sth["_qual"], st["B25003_E002"]),
        "sizeShare": round(sth["_size"] * 100, 1),
        "zipQual": zip_qual,
        "topHomes": top_homes, "topShare": pct1(top_homes, zip_qual),
        "topFirst": {k: top[0][k] for k in ("id", "name", "county", "qual", "qualShare", "metro")},
        "topLast": {k: top[-1][k] for k in ("id", "name", "qual")},
        "topCounties": len({r["countyFips"] for r in top}),
        "zipsOver50": sum(1 for r in ranked if (r["qualShare"] or 0) >= 50),
        "zips2000": sum(1 for r in ranked if (r["qual"] or 0) >= 2000),
        "listZips": len(with_list),
        "listUnder2500": sum(1 for r in with_list if r["listSqft"] < 2500),
        "topListZips": sum(1 for r in top if r["listSqft"]),
        "topListUnder2500": sum(1 for r in top if r["listSqft"] and r["listSqft"] < 2500),
        "zhviMonth": zhvi_month, "zhviZips": sum(1 for r in ranked if r["zhvi"]),
        "topZhviOver": sum(1 for r in top if r["zhvi"] and r["zhvi"] >= ZHVI_GAP),
        "division": division_name, "ahsYear": settings["ahs_year"], "ahsRecords": model_info["records"],
        "ahsAllUnder2500": model_info["allHomesUnder2500"], "ahsOverall": model_info["overall"],
        "ahsMetros": model_info["metros"], "ahsCells": model_info["cells"],
        "model": {k: {g: round(model[k][g] * 100, 1) for g in BEDROOMS} for k, _, _ in SCENARIOS},
        "surveyShare": round(sum(r["_survey"] * r["under"] for r in zip_recs if r["_survey"] is not None and r["under"])
                             / sum(r["under"] for r in zip_recs if r["_survey"] is not None and r["under"]) * 100, 1),
        "check": check,
    }
    for key, v, s in SCENARIOS[1:]:
        p = key[1:]
        stats[f"qual{p}"] = sth[f"qual{p}"]
        stats[f"under{p}"] = sth[f"under{p}"]
        best = min(ranked, key=lambda r: r[f"rank{p}"])
        stats[f"first{p}"] = {k: best[k] for k in ("id", "name", "county")} | {"qual": best[f"qual{p}"]}
        base_top = {r["id"] for r in top}
        stats[f"overlap{p}"] = sum(1 for r in ranked if r[f"rank{p}"] <= TOP and r["id"] in base_top)

    def region_figures(members):
        own = sum(r["ownerHomes"] or 0 for r in members)
        q = sum(r["qual"] or 0 for r in members)
        return {"zips": len(members), "topZips": sum(r["top"] for r in members), "ownerHomes": own, "qual": q,
                "qualShare": pct1(q, own) if own else None, "stateShare": pct1(q, zip_qual)}

    region_stats = {r["id"]: region_figures([z for z in zip_recs if z["county"] in set(r["counties"])]) for r in regions}
    rest = region_figures([z for z in zip_recs if z["county"] not in region_of])
    stats["rest"] = rest
    order = sorted(regions, key=lambda r: -region_stats[r["id"]]["qual"])
    charts = {
        "regionQual": [{"label": r["short"], "sub": f"{region_stats[r['id']]['topZips']} of the top {TOP}",
                        "values": [region_stats[r["id"]]["qual"]]} for r in order]
                      + [{"label": "Rest of state", "sub": f"{rest['topZips']} of the top {TOP}", "values": [rest["qual"]]}],
        "regionShare": [{"label": r["short"], "sub": f"{region_stats[r['id']]['ownerHomes']:,} owner homes",
                         "values": [region_stats[r["id"]]["qualShare"]]} for r in order]
                       + [{"label": "Rest of state", "sub": f"{rest['ownerHomes']:,} owner homes", "values": [rest["qualShare"]]}],
        "scenarios": [{"label": label(k), "sub": f"{sth['under' + ('' if k == 'base' else k[1:])]:,} under ${v}K",
                       "values": [sth["qual" + ("" if k == "base" else k[1:])]]}
                      for k, v, s in sorted(SCENARIOS, key=lambda x: x[1])],
        "sizeModel": [{"label": BEDROOM_LABELS[g], "values": [round(model["base"][g] * 100, 1)]} for g in BEDROOMS],
    }
    for r in zip_recs + county_recs:
        for k in [k for k in r if k.startswith("_")]:
            del r[k]
    return {"zip": zip_recs, "county": county_recs}, {"stats": stats, "regions": region_stats, "charts": charts}, roll_rows


def pearson(xs, ys):
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    sxx, syy = sum((x - mx) ** 2 for x in xs), sum((y - my) ** 2 for y in ys)
    return sxy / (sxx * syy) ** 0.5 if sxx and syy else None


def ranks(values):
    order = sorted(range(len(values)), key=lambda i: values[i])
    out = [0.0] * len(values)
    for pos, i in enumerate(order):
        out[i] = pos
    return out


def logit(p):
    p = min(max(p, 0.005), 0.995)
    return math.log(p / (1 - p))


def solve(a, b):
    """Solve a x = b for a small square system (Gaussian elimination with pivoting)."""
    n = len(a)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for i in range(n):
        piv = max(range(i, n), key=lambda k: abs(m[k][i]))
        m[i], m[piv] = m[piv], m[i]
        for k in range(i + 1, n):
            f = m[k][i] / m[i][i]
            for j in range(i, n + 1):
                m[k][j] -= f * m[i][j]
    x = [0.0] * n
    for i in reversed(range(n)):
        x[i] = (m[i][n] - sum(m[i][j] * x[j] for j in range(i + 1, n))) / m[i][i]
    return x


def fit_binomial(rows):
    """Logistic regression on grouped counts: rows of (features, trials, successes). Returns the coefficients."""
    k = len(rows[0][0])
    beta = [0.0] * k
    for _ in range(40):
        a = [[1e-9 * (i == j) for j in range(k)] for i in range(k)]
        g = [0.0] * k
        for x, n, y in rows:
            eta = sum(u * v for u, v in zip(x, beta))
            p = min(max(1 / (1 + math.exp(-eta)), 1e-6), 1 - 1e-6)
            w = n * p * (1 - p)
            z = eta + (y / n - p) / (p * (1 - p))
            for i in range(k):
                g[i] += w * x[i] * z
                for j in range(k):
                    a[i][j] += w * x[i] * x[j]
        beta = solve(a, g)
    return beta


def expit(x, beta):
    return 1 / (1 + math.exp(-sum(u * v for u, v in zip(x, beta))))


def calibrate(zip_recs, covered):
    """Fit, per scenario, the appraisal rolls' size share to the survey size share, the share of homes under the
    value threshold and the median listing size. Returns {scenario: {"predict", "rows", "holdout", ...}}; empty
    when the state has no public rolls."""
    fits = {}
    for key, _, _ in SCENARIOS:
        p = "" if key == "base" else key[1:]

        def feats(r, with_list, lo=None, hi=None, p=p):
            x = [1.0, logit(r[f"_survey{p}"]), r[f"under{p}"] / r["ownerHomes"]]
            if with_list:
                sq = r["listSqft"] if lo is None else min(max(r["listSqft"], lo), hi)
                x.append(math.log(sq))
            return x

        rows = [r for r in zip_recs if r["id"] in covered and r["ownerHomes"] >= MIN_OWNER and r["listSqft"]
                and r[f"_survey{p}"] is not None and covered[r["id"]][key][0] >= ROLL_UNDER_MIN]
        if len(rows) < CAL_MIN:
            continue
        data = lambda rs, wl: [(feats(r, wl), covered[r["id"]][key][0], covered[r["id"]][key][1]) for r in rs]
        full, nolist = fit_binomial(data(rows, True)), fit_binomial(data(rows, False))
        sq = sorted(r["listSqft"] for r in rows)
        lo, hi = sq[len(sq) // 100], sq[-1 - len(sq) // 100]

        def predict(r, p, full=full, nolist=nolist, lo=lo, hi=hi, feats=feats):
            return expit(feats(r, True, lo, hi), full) if r["listSqft"] else expit(feats(r, False), nolist)

        # Test: fit on every county but one, predict that county's ZIP codes.
        holdout = {}
        groups = sorted({r["county"] for r in rows})
        if len(groups) > 1:
            for g in groups:
                train = [r for r in rows if r["county"] != g]
                beta = fit_binomial(data(train, True))
                for r in rows:
                    if r["county"] == g:
                        holdout[r["id"]] = expit(feats(r, True), beta)
        fits[key] = {"predict": predict, "rows": rows, "holdout": holdout, "groups": groups,
                     "coef": [round(b, 3) for b in full], "listRange": [lo, hi]}
    return fits


def error_summary(pairs):
    """pairs of (predicted share, roll share), as fractions: the gaps in percentage points."""
    diffs = sorted(abs(a - b) * 100 for a, b in pairs)
    signed = sorted((a - b) * 100 for a, b in pairs)
    n = len(diffs)
    return {"medianAbsDiff": round(diffs[n // 2], 1), "medianDiff": round(signed[n // 2], 1),
            "within5": round(sum(d <= 5 for d in diffs) / n * 100), "within10": round(sum(d <= 10 for d in diffs) / n * 100)}


def parcel_compare(zip_recs, covered, info, fits):
    """Put the appraisal rolls' counts on the ZIP codes they cover, and summarize how the size model does against
    them: the survey step alone, and the full model predicting each county from the other. Returns the summary
    for meta.json and the roll's counts per ZIP code for the download."""
    roll_rows = []
    for r in zip_recs:
        c = covered.get(r["id"])
        under, both = c["base"] if c else (0, 0)
        r.update({"rollHomes": c["homes"] if c else None, "rollQual": both if c else None,
                  "rollShare": half_up(both / c["homes"] * 100) if c and c["homes"] else None,
                  "rollSize": half_up(both / under * 100) if under else None})
        if c:
            roll_rows.append([r["id"], r["name"], r["county"], c["homes"]] + [n for k, _, _ in SCENARIOS for n in c[k]])
    if not fits:
        return None, roll_rows
    out = {"districts": info, "scenarios": {}}
    for key, v, s in SCENARIOS:
        if key not in fits:
            continue
        p = "" if key == "base" else key[1:]
        f = fits[key]
        rows = f["rows"]
        roll = {r["id"]: covered[r["id"]][key] for r in rows}
        under = sum(u for u, _ in roll.values())
        both = sum(b for _, b in roll.values())
        homes = sum(covered[r["id"]]["homes"] for r in rows)
        share = lambda r: roll[r["id"]][1] / roll[r["id"]][0]
        sc = {"label": label(key), "zips": len(rows), "rollHomes": homes, "rollUnder": under, "rollBoth": both,
              "rollSize": round(both / under * 100, 1),
              "surveySize": round(sum(r[f"_survey{p}"] * roll[r["id"]][0] for r in rows) / under * 100, 1),
              "survey": error_summary([(r[f"_survey{p}"], share(r)) for r in rows]),
              "fit": error_summary([(r[f"_size{p}"], share(r)) for r in rows]),
              "coef": f["coef"], "listRange": f["listRange"]}
        if f["holdout"]:
            h = f["holdout"]
            sc["holdout"] = error_summary([(h[r["id"]], share(r)) for r in rows])
            sc["holdoutSize"] = round(sum(h[r["id"]] * roll[r["id"]][0] for r in rows) / under * 100, 1)
            sc["holdoutCounties"] = [
                {"county": g, "zips": sum(r["county"] == g for r in rows),
                 "rollSize": round(sum(roll[r["id"]][1] for r in rows if r["county"] == g)
                                   / sum(roll[r["id"]][0] for r in rows if r["county"] == g) * 100, 1),
                 "modelSize": round(sum(h[r["id"]] * roll[r["id"]][0] for r in rows if r["county"] == g)
                                    / sum(roll[r["id"]][0] for r in rows if r["county"] == g) * 100, 1),
                 **error_summary([(h[r["id"]], share(r)) for r in rows if r["county"] == g])}
                for g in f["groups"]]
            sc["sizeCorr"] = round(pearson([h[r["id"]] for r in rows], [share(r) for r in rows]), 2)
        sc["surveyCorr"] = round(pearson([r[f"_survey{p}"] for r in rows], [share(r) for r in rows]), 2)
        sc["rankCorr"] = round(pearson(ranks([r[f"_qual{p}"] for r in rows]), ranks([roll[r["id"]][1] for r in rows])), 2)
        out["scenarios"][key] = sc
    out["zips"] = out["scenarios"]["base"]["zips"] if "base" in out["scenarios"] else 0
    out["homes"] = out["scenarios"]["base"]["rollHomes"] if "base" in out["scenarios"] else 0
    out["coveredZips"] = len(roll_rows)
    return out, roll_rows


CSV_COLUMNS = [
    ("rank", "Rank"), ("id", "ZIP"), ("name", "Town"), ("county", "County"), ("metro", "Metro"),
    ("qual", "Est. qualifying homes (<$500K and <2,500 sq ft)"), ("qualShare", "Qualifying % of owner homes"),
    ("ownerHomes", "Owner-occupied homes"), ("under", "Owner homes under $500K (Census count)"),
    ("underShare", "% under $500K"), ("sizeShare", "Modeled % of those under 2,500 sq ft"),
    ("homeValue", "Median home value (Census)"), ("ownerRate", "Owner-occupied rate %"),
    ("renterRate", "Renter-occupied rate %"), ("income", "Median household income (Census)"),
    ("ownerMarket", "Owner-heavy, above-median income (70%+ owners and income >= state median, 1 = yes)"),
    ("listSqft", "Median listing sq ft (Realtor.com, 12 months)"), ("zhvi", "Zillow typical home value"),
    ("qual400", "Est. homes <$400K and <2,000 sq ft"), ("rank400", "Rank at $400K / 2,000"),
    ("qual750", "Est. homes <$750K and <3,000 sq ft"), ("rank750", "Rank at $750K / 3,000"),
    ("rollHomes", "Homes on the county appraisal roll (Harris and Dallas counties)"),
    ("rollQual", "Appraisal-roll homes <$500K and <2,500 sq ft (Harris and Dallas counties)"),
    ("note", "Note"),
]


def write_csv(path, zip_recs):
    rows = sorted((r for r in zip_recs if r["rank"] is not None), key=lambda r: r["rank"])
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow([h for _, h in CSV_COLUMNS])
        w.writerows([r[k] for k, _ in CSV_COLUMNS] for r in rows)
    return path


def write_roll_csv(path, roll_rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["ZIP", "Town", "County", "Homes on the appraisal roll"]
                   + [h for _, v, s in SCENARIOS for h in (f"Homes under ${v}K", f"Homes under ${v}K and under {s:,} sq ft")])
        w.writerows(sorted(roll_rows))
    return path


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--state", required=True, choices=sorted(DIVISIONS))
    ap.add_argument("--edition", required=True, choices=sorted(EDITIONS))
    ap.add_argument("--publish", action="store_true", help="write to src/data (new editions only)")
    args = ap.parse_args()
    st = args.state.lower()
    attrs, meta, roll_rows = build(args.state, args.edition)
    meta.update({"report": f"{st}-home-value-size", "edition": args.edition, "source": "pipeline/value_size.py"})
    out = (ROOT / "src/data" if args.publish else ROOT / "pipeline/out") / st / "home-value-size" / args.edition
    if args.publish and out.exists():
        raise SystemExit(f"{out.relative_to(ROOT)} exists. Published editions are frozen; build a new edition instead.")
    paths = [write_json(out / "attrs.json", attrs), write_json(out / "meta.json", meta),
             write_csv(out / f"{st}-home-value-size-zips.csv", attrs["zip"])]
    if roll_rows:
        paths.append(write_roll_csv(out / f"{st}-appraisal-roll-zips.csv", roll_rows))
    for p in paths:
        print(f"wrote {p.relative_to(ROOT)} ({p.stat().st_size:,} bytes)")
    if not args.publish:
        with open(out / "zips.csv", "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["zip"])
            w.writerows([r["id"]] for r in attrs["zip"])
    print("key figures:", meta["stats"])


if __name__ == "__main__":
    main()
