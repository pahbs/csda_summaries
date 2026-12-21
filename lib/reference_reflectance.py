"""Reference Site Reflectance Check: html/reference_reflectance.html.

Satellite reflectance against instrumented reference sites (RadCalNet, HYPERNETS land masts, AERONET-OC
water platforms), scene by scene. The matchups come from the comparison pipeline (code: repository reference_reflectance,
~/code/reference_reflectance; data and results on ADAPT: /explore/nobackup/people/pmontesa/radcalnet_compare), whose export step
writes dash_matchups.json, dash_reference.json, dash_catalog.json and dash_sites.json. This builder splits them into one
small file per site in the data repository (reference_reflectance/<site>.json, read by the page when the site is picked)
and writes the page with the site list, band metadata and methods.

    python lib/reference_reflectance.py build [pipeline folder]
    python lib/data_repo.py push "reference reflectance refresh"
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

import pandas as pd

import data_repo

REPO = Path(__file__).resolve().parents[1]
PAGE = REPO / "html" / "reference_reflectance.html"
TEMPLATE = Path(__file__).with_name("reference_reflectance_template.html")
LAND = Path(__file__).with_name("archive_dashboard_land.txt")
SOURCE = Path("/explore/nobackup/people/pmontesa/radcalnet_compare")

BANDS = ["coastal_blue", "blue", "green_i", "green", "yellow", "red", "rededge", "rededge2", "nir"]
# per-scene fields kept for the page (bands go in their own arrays)
FIELDS = ["date", "constellation", "sensor", "scene", "level", "clear", "cloud", "off_nadir", "sun_el", "aod", "ref_dt_min", "rsr"]
# RSR band centers (nm): the response-weighted mean wavelength of each curve in csda_rsr_curve_data.csv
RSR_CENTER_FILE = SOURCE / "rsr_centers.json"
# RSR curves for the band picker: each band's response on a 5 nm grid (rcn_pipeline.py rsr)
RSR_CURVE_FILE = SOURCE / "rsr_curves.json"


def _r(v, n=4):
    return None if v is None or (isinstance(v, float) and v != v) else round(v, n) if isinstance(v, float) else v


def _site_files(src: Path, out: Path) -> dict:
    """One JSON file per site: scenes (columnar: field lists and per-band sat/ref arrays), the daily reference and the
    catalog by year and constellation. Returns per-site counts for the page's site list."""
    m = json.load(open(src / "dash_matchups.json"))["rows"]
    ref = json.load(open(src / "dash_reference.json"))["rows"]
    cat = json.load(open(src / "dash_catalog.json"))["rows"]
    by_site = defaultdict(list)
    for r in m:
        by_site[r["site"]].append(r)
    ref_site = defaultdict(list)
    for r in ref:
        ref_site[r["site"]].append(r)
    cat_site = defaultdict(lambda: defaultdict(lambda: [0, 0]))
    for r in cat:
        k = (r["month"][:4], r["constellation"])
        cat_site[r["site"]][k][0] += r["items"]
        cat_site[r["site"]][k][1] += r["read"]
    counts = {}
    for site in set(by_site) | set(ref_site) | set(cat_site):
        rows = sorted(by_site.get(site, []), key=lambda r: r["date"])
        scenes = {f: [_r(r.get(f)) for r in rows] for f in FIELDS}
        scenes["level"] = ["T" if x == "Top of atmosphere" else "S" for x in scenes["level"]]
        sat = {b: [_r(r.get(f"sat_{b}")) for r in rows] for b in BANDS if any(r.get(f"sat_{b}") is not None for r in rows)}
        refb = {b: [_r(r.get(f"ref_{b}")) for r in rows] for b in sat}
        daily = sorted(ref_site.get(site, []), key=lambda r: r["date"])
        dref = {"date": [r["date"] for r in daily]}
        for lv in ("ref", "toa"):
            for b in BANDS:
                v = [_r(r.get(f"{lv}_{b}")) for r in daily]
                if any(x is not None for x in v):
                    dref[f"{lv}_{b}"] = v
        catalog = [[y, c, n, k] for (y, c), (n, k) in sorted(cat_site.get(site, {}).items())]
        (out / f"{site}.json").write_text(json.dumps({"scenes": scenes, "sat": sat, "ref": refb, "daily": dref, "catalog": catalog},
                                                     separators=(",", ":"), allow_nan=False), encoding="utf-8")
        counts[site] = dict(scenes=len(rows), matched=sum(1 for r in rows if any(r.get(f"ref_{b}") is not None for b in BANDS)),
                            items=sum(n for n, _ in cat_site.get(site, {}).values()))
    return counts


def build(src: Path = SOURCE) -> Path:
    out = data_repo.folder("reference_reflectance")
    for f in out.glob("*.json"):
        f.unlink()
    counts = _site_files(src, out)
    sites = [dict(s, **counts.get(s["site"], dict(scenes=0, matched=0, items=0)))
             for s in json.load(open(src / "dash_sites.json"))["rows"]]
    sites = [s for s in sites if s["items"] or s["scenes"]]
    centers = json.loads(RSR_CENTER_FILE.read_text()) if RSR_CENTER_FILE.exists() else {}
    curves = json.loads(RSR_CURVE_FILE.read_text()) if RSR_CURVE_FILE.exists() else None
    data = dict(sites=sites, rsr_center=centers, rsr=curves, land=LAND.read_text(encoding="utf-8").strip(),
                updated=f"{pd.Timestamp.today():%-d %b %Y}", data_base=data_repo.DATA_URL + "reference_reflectance/")
    PAGE.write_text(TEMPLATE.read_text(encoding="utf-8").replace("/*DATA*/null", json.dumps(data, separators=(",", ":")).replace("</", "<\\/")),
                    encoding="utf-8")
    size = sum(f.stat().st_size for f in out.glob("*.json"))
    print(PAGE, f"{PAGE.stat().st_size / 1e6:.2f} MB;", len(sites), "sites;", f"site files {size / 1e6:.1f} MB in {out}")
    return PAGE


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "build":
        build(Path(sys.argv[2]) if len(sys.argv) > 2 else SOURCE)
    else:
        print(__doc__)
