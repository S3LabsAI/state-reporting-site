"""Count homes by value and living area from county appraisal district rolls, per ZIP code.

The appraisal rolls hold every home's market value and living area, so "valued under $500,000 and under
2,500 square feet" can be counted exactly where a district publishes its roll. value_size.py uses these counts
to check its statewide estimate; they are not part of the estimate. Districts covered: Harris (Houston) and
Dallas, the two largest Texas counties.

Homes counted: single-family homes, townhomes, condominiums and mobile homes on the residential roll (state
class A), with a market value and a living area above zero. Unlike the Census count this includes rented homes.
"""
import csv
import io
import sys
import zipfile
from collections import Counter, defaultdict

import sources

csv.field_size_limit(sys.maxsize)


def _tally(scenarios):
    return defaultdict(lambda: {"homes": 0, **{k: [0, 0] for k, _, _ in scenarios}})


def _add(t, z, value, area, scenarios):
    rec = t[z]
    rec["homes"] += 1
    for k, v, s in scenarios:
        if value < v * 1000:
            rec[k][0] += 1
            rec[k][1] += area < s


def harris(year, scenarios):
    """HCAD real_acct.txt: tab-delimited; state_class A1-A4, tot_mkt_val, bld_ar, site_addr_3 (ZIP)."""
    t, classes = _tally(scenarios), Counter()
    with zipfile.ZipFile(sources.hcad_real_accounts(year)) as z, z.open("real_acct.txt") as f:
        rd = csv.reader(io.TextIOWrapper(f, encoding="latin1", newline=""), delimiter="\t", quoting=csv.QUOTE_NONE)
        hdr = [h.strip() for h in next(rd)]
        c = {h: hdr.index(h) for h in ("site_addr_3", "state_class", "bld_ar", "tot_mkt_val")}
        for row in rd:
            if len(row) <= c["tot_mkt_val"]:
                continue
            cls = row[c["state_class"]].strip()
            if cls not in ("A1", "A2", "A3", "A4"):
                continue
            try:
                value, area = float(row[c["tot_mkt_val"]] or 0), float(row[c["bld_ar"]] or 0)
            except ValueError:
                continue
            zp = row[c["site_addr_3"]].strip()[:5]
            if value <= 0 or area <= 0 or len(zp) != 5 or not zp.isdigit():
                continue
            classes[cls] += 1
            _add(t, zp, value, area, scenarios)
    return t, dict(classes)


def dallas(year, scenarios):
    """DCAD: ACCOUNT_APPRL_YEAR (TOT_VAL, SPTD_CODE A*), RES_DETAIL (TOT_LIVING_AREA_SF), ACCOUNT_INFO (PROPERTY_ZIPCODE)."""
    t, classes = _tally(scenarios), Counter()
    with zipfile.ZipFile(sources.dcad_current(year)) as z:
        def rows(name):
            return csv.DictReader(io.TextIOWrapper(z.open(name), encoding="latin1", newline=""))
        value, cls = {}, {}
        for r in rows("ACCOUNT_APPRL_YEAR.CSV"):
            code = (r["SPTD_CODE"] or "").strip()
            if code.startswith("A"):
                try:
                    value[r["ACCOUNT_NUM"]] = float(r["TOT_VAL"] or 0)
                    cls[r["ACCOUNT_NUM"]] = code
                except ValueError:
                    pass
        area = Counter()
        for r in rows("RES_DETAIL.CSV"):
            a = r["ACCOUNT_NUM"]
            if a in value:
                try:
                    area[a] = max(area[a], float(r["TOT_LIVING_AREA_SF"] or 0))
                except ValueError:
                    pass
        for r in rows("ACCOUNT_INFO.CSV"):
            a = r["ACCOUNT_NUM"]
            zp = (r["PROPERTY_ZIPCODE"] or "").strip()[:5]
            if a not in value or value[a] <= 0 or area[a] <= 0 or len(zp) != 5 or not zp.isdigit():
                continue
            classes[cls[a]] += 1
            _add(t, zp, value[a], area[a], scenarios)
    return t, dict(classes)


DISTRICTS = {"TX": [("Harris", "Harris Central Appraisal District", harris), ("Dallas", "Dallas Central Appraisal District", dallas)]}


def counts(state, year, scenarios):
    """{zip: {"homes": n, scenario: [under value, under value and size]}} summed over the districts, and a summary of each."""
    total, info = _tally(scenarios), []
    for county, name, fn in DISTRICTS.get(state, []):
        t, classes = fn(year, scenarios)
        for z, rec in t.items():
            total[z]["homes"] += rec["homes"]
            for k, _, _ in scenarios:
                total[z][k][0] += rec[k][0]
                total[z][k][1] += rec[k][1]
        base = scenarios[0][0]
        info.append({"county": county, "district": name, "year": year, "homes": sum(r["homes"] for r in t.values()),
                     "under": sum(r[base][0] for r in t.values()), "both": sum(r[base][1] for r in t.values()),
                     "classes": classes})
        print(f"parcel check {county}: {info[-1]}")
    return total, info
