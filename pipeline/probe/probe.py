"""One-off source probe: which public files exist and what their columns are. Output goes to probe.log."""
import csv, io, re, sys, urllib.request, zipfile, tempfile, os, traceback

UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"}

def get(url, timeout=120):
    return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout)

def head(url):
    try:
        r = urllib.request.urlopen(urllib.request.Request(url, headers=UA, method="HEAD"), timeout=60)
        print(f"HEAD {r.status} {r.headers.get('Content-Length')} {r.headers.get('Last-Modified')} {url}")
        return True
    except Exception as e:
        print(f"HEAD FAIL {e} {url}")
        return False

def hrefs(url, pat):
    try:
        html = get(url).read().decode("utf-8", "replace")
    except Exception as e:
        print(f"PAGE FAIL {e} {url}")
        return []
    found = sorted(set(h for h in re.findall(r'href=["\']([^"\']+)["\']', html, flags=re.I) if re.search(pat, h, flags=re.I)))
    print(f"PAGE {url}: {len(html)} bytes, {len(found)} matching links")
    for h in found[:80]:
        print("   ", h)
    return found

def fetch(url, dest):
    with get(url, timeout=600) as r, open(dest, "wb") as f:
        while chunk := r.read(1 << 20):
            f.write(chunk)
    print(f"GOT {os.path.getsize(dest):,} bytes {url}")

def peek_zip(path, want=None, rows=3, enc="latin1"):
    z = zipfile.ZipFile(path)
    for i in z.infolist():
        print(f"    {i.filename}  {i.file_size:,}")
    for i in z.infolist():
        if want and not re.search(want, i.filename, flags=re.I):
            continue
        with z.open(i) as f:
            t = io.TextIOWrapper(f, encoding=enc, newline="")
            print(f"  --- {i.filename}")
            for n, line in enumerate(t):
                if n > rows:
                    break
                print("   ", line.rstrip("\r\n")[:3000])

def section(name, fn):
    print(f"\n===== {name} =====", flush=True)
    try:
        fn()
    except Exception:
        traceback.print_exc(file=sys.stdout)
    sys.stdout.flush()

tmp = tempfile.mkdtemp()

def census():
    base = "https://www2.census.gov/programs-surveys/acs/summary_file"
    for y in (2025, 2024):
        for t in ("b25075", "b25042", "b25032", "b25003", "b25077", "b25018"):
            head(f"{base}/{y}/table-based-SF/data/5YRData/acsdt5y{y}-{t}.dat")
    head("https://files.zillowstatic.com/research/public_csvs/zhvi/Zip_zhvi_uc_sfrcondo_tier_0.33_0.67_sm_sa_month.csv")
    head("https://econdata.s3-us-west-2.amazonaws.com/Reports/Core/RDC_Inventory_Core_Metrics_Zip_History.csv")

def ahs():
    url = "https://www2.census.gov/programs-surveys/ahs/2023/AHS%202023%20National%20PUF%20v1.1%20CSV.zip"
    p = os.path.join(tmp, "ahs.zip")
    fetch(url, p)
    z = zipfile.ZipFile(p)
    for i in z.infolist():
        print(f"    {i.filename}  {i.file_size:,}")
    name = [n for n in z.namelist() if re.search(r"household", n, flags=re.I)][0]
    with z.open(name) as f:
        rd = csv.reader(io.TextIOWrapper(f, encoding="latin1", newline=""))
        hdr = next(rd)
        print("    columns:", len(hdr))
        want = ["CONTROL", "TENURE", "BLD", "UNITSIZE", "BEDROOMS", "TOTROOMS", "MARKETVAL", "DIVISION", "OMB13CBSA", "WEIGHT", "YRBUILT", "INTSTATUS", "UNITSF", "LOTSIZE"]
        idx = {w: hdr.index(w) for w in want if w in hdr}
        print("    found:", idx)
        print("    like SF/SIZE:", [h for h in hdr if "SIZE" in h or h.endswith("SF") or "SQ" in h])
        for n, row in enumerate(rd):
            if n >= 8:
                break
            print("   ", {w: row[i] for w, i in idx.items()})

def hcad():
    hrefs("https://hcad.org/hcad-online-services/pdata/", r"pdata|download|\.zip")
    hrefs("https://hcad.org/pdata/pdata-property-downloads.html", r"\.zip|download")
    ok = False
    for y in (2026, 2025):
        u = f"https://download.hcad.org/data/CAMA/{y}/Real_acct_owner.zip"
        if head(u):
            head(f"https://download.hcad.org/data/CAMA/{y}/Real_building_land.zip")
            p = os.path.join(tmp, "hcad.zip")
            fetch(u, p)
            peek_zip(p, r"real_acct")
            ok = True
            break
    if not ok:
        print("no HCAD file found at the usual address")

def dcad():
    links = hrefs("https://www.dallascad.org/DataProducts.aspx", r"\.zip|ViewPDFs|DATA")
    cur = [l for l in links if re.search(r"DCAD2026_CURRENT", l, flags=re.I)] or [l for l in links if re.search(r"2026.*CURRENT|CURRENT.*2026", l, flags=re.I)]
    print("  picked:", cur[:3])
    if cur:
        u = cur[0]
        if not u.startswith("http"):
            u = "https://www.dallascad.org/" + u.lstrip("/")
        u = u.replace(" ", "%20").replace("\\", "%5C")
        p = os.path.join(tmp, "dcad.zip")
        fetch(u, p)
        peek_zip(p, r"ACCOUNT_INFO|ACCOUNT_APPRL_YEAR|RES_DETAIL", rows=2)

def tad():
    links = hrefs("https://www.tad.org/resources/data-downloads", r"\.zip|PropertyData|download", )
    cur = [l for l in links if re.search(r"PropertyData.*R.*2026|2026.*Resid|PropertyData_R|Residential", l, flags=re.I)]
    print("  picked:", cur[:5])
    for u in cur[:1]:
        if not u.startswith("http"):
            u = "https://www.tad.org/" + u.lstrip("/")
        u = u.replace(" ", "%20")
        p = os.path.join(tmp, "tad.zip")
        fetch(u, p)
        peek_zip(p, r".", rows=2)

def others():
    hrefs("https://traviscad.org/publicinformation", r"\.zip|export|largefiles")
    hrefs("https://www.bcad.org/data-downloads/", r"\.zip|download|export")
    hrefs("https://www.collincad.org/downloads", r"\.zip|download|export|data\.texas")
    hrefs("https://www.dentoncad.com/data-extracts/", r"\.zip|download|export")
    hrefs("https://www.fbcad.org/reports-and-data/", r"\.zip|download|export")

for name, fn in (("census", census), ("ahs", ahs), ("hcad", hcad), ("dcad", dcad), ("tad", tad), ("others", others)):
    section(name, fn)
