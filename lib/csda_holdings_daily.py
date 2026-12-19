"""Daily check of what CSDA holds: new items in each imaging collection of the CSDA STAC since the previous run.

The CSDA STAC (https://csdap.earthdata.nasa.gov/stac) gives no item counts and no common ingest time, so every run
lists each collection's item ids (with acquisition time and product type) and compares them with the previous list.
An item new to the list is a CSDA addition, whatever its acquisition date: recent tasking or an archive purchase.
  acquired_recent   new items acquired within RECENT_DAYS of the run (ongoing deliveries)
  acquired_older    new items acquired earlier (archive orders, backfill)
A collection whose listing fails, or comes back more than SHORT smaller than the last one, keeps its previous list and
is reported as not checked, so an outage never reads as removals.

Large collections (WINDOWED: Planet, about 18 million items) are listed in full only on FULL_DAY of the month. Other
nights they list only items acquired in their last N days (about 0.5% of Planet) and are compared with the stored list
over the same days. Archive purchases of items acquired before that window show up at the next full listing.

Run by archive_density_daily.sh beside the vendor fetches (it searches CSDA only). Files in STORE/csda/:
  <collection>.pkl          the current list (id, datetime, product)
  csda_additions.csv        one row per collection and product per run (the first run records the totals only)
  csda_new_items.csv        the new items themselves, the last KEEP_DAYS days
both copied to the data repository's archive_density/ folder.

  python csda_holdings_daily.py [collection ...]
"""
import sys
import time
from typing import Optional
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd
import requests

import archive_density as a
import data_repo

STAC = "https://csdap.earthdata.nasa.gov/stac"
FOLDER = a.STORE / "csda"
ADDITIONS, ITEMS = FOLDER / "csda_additions.csv", FOLDER / "csda_new_items.csv"
RECENT_DAYS, KEEP_DAYS, SHORT = 30, 90, 0.05
# Collections listed nightly by acquisition date only (days back), in full on FULL_DAY of the month: Planet arrives in
# CSDA weeks after acquisition (newest 45 days old on 2026-12-18), so a year covers the delivery lag.
WINDOWED, FULL_DAY = {"planet": 365}, 1
# Imaging collections and their data owners. Left out: radio occultation and weather (geooptics, spire, planetiq,
# tomorrow: a million items or more each, not imagery).
COLLECTIONS = {
    "airbus-optical": "Airbus", "airbus": "Airbus", "airbus-dem": "Airbus",
    "planet": "Planet", "planet-tanager": "Planet",
    "maxar-legion": "Vantor", "maxar-sdx": "Vantor", "pgc-earthdem": "PGC",
    "satellogic": "Satellogic", "hydrosat": "Hydrosat", "kuvaspace": "Kuva Space",
    "blacksky": "BlackSky", "pixxel": "Pixxel", "wyvern": "Wyvern", "orbitalsidekick": "Orbital Sidekick",
    "ororatech": "OroraTech", "muon": "Muon Space", "ghgsat": "GHGSat", "desis": "Teledyne", "imagesat": "ImageSat",
    "iceye": "ICEYE", "umbra": "Umbra", "capellaspace": "Capella", "mda": "MDA",
}
PRODUCT = ["csda:item_type", "pl:item_type", "eo:instrument"]   # first one an item has names its product
COLUMNS = ["date", "run", "vendor", "collection", "product", "new_items", "acquired_recent", "acquired_older",
           "removed", "total", "newest_acquired", "oldest_acquired", "checked"]


def listing(collection: str, session: requests.Session, since: Optional[pd.Timestamp] = None) -> pd.DataFrame:
    """Every item of a collection (acquired since `since`, if given): id, acquisition time (datetime, else
    start_datetime) and product."""
    body = {"collections": [collection], "limit": 1000, "fields": {
        "include": ["id", "properties.datetime", "properties.start_datetime"] + [f"properties.{p}" for p in PRODUCT],
        "exclude": ["assets", "links", "geometry", "bbox"]}}
    if since is not None:
        body["datetime"] = f"{since:%Y-%m-%dT%H:%M:%SZ}/.."
    rows, url, method = [], f"{STAC}/search", "POST"
    while url:
        for attempt in range(6):
            try:
                r = session.post(url, json=body, timeout=180) if method == "POST" else session.get(url, timeout=180)
                if r.status_code in (429, 500, 502, 503, 504):
                    raise requests.HTTPError(str(r.status_code))
                r.raise_for_status()
                page = r.json()
                break
            except (requests.RequestException, ValueError):
                if attempt == 5:
                    raise
                time.sleep(5 * 2 ** attempt)
        for f in page.get("features", []):
            p = f.get("properties", {})
            rows.append((f["id"], p.get("datetime") or p.get("start_datetime"),
                         next((str(p[k]) for k in PRODUCT if p.get(k)), "")))
        nxt = next((l for l in page.get("links", []) if l.get("rel") == "next"), None)
        url = nxt and nxt["href"]
        method = (nxt or {}).get("method", "GET")
        body = (nxt or {}).get("body", body)
    t = pd.DataFrame(rows, columns=["id", "datetime", "product"]).drop_duplicates("id")
    t["datetime"] = pd.to_datetime(t.datetime, utc=True, errors="coerce")
    return t


def check(collection: str, now: pd.Timestamp, today: str) -> tuple:
    """(addition rows, new item rows) for one collection; saves its new list when the check is sound."""
    path = FOLDER / f"{collection}.pkl"
    base = {"date": today, "run": now.strftime("%Y-%m-%dT%H:%MZ"), "vendor": COLLECTIONS[collection], "collection": collection}
    old = pd.read_pickle(path) if path.exists() else None
    # Windowed night: list and compare only the items acquired in the last WINDOWED days; the rest of the stored list stands
    since = None
    if collection in WINDOWED and old is not None and now.day != FULL_DAY:
        since = (now - pd.Timedelta(days=WINDOWED[collection])).floor("D")
    try:
        listed = listing(collection, requests.Session(), since)
    except Exception as e:
        print(f"{collection}: listing failed ({e}); kept the previous list", flush=True)
        return [dict(base, product="", checked="failed", total="" if old is None else len(old))], []
    inside = old.datetime >= since if since is not None else None   # stored items in the window (NaT stays outside)
    compared = old[inside] if since is not None else old
    if compared is not None and len(listed) < (1 - SHORT) * len(compared):
        print(f"{collection}: {len(listed)} items, down from {len(compared)}; kept the previous list", flush=True)
        return [dict(base, product="", checked="short", total=len(old))], []
    new = pd.concat([old[~inside], listed], ignore_index=True).drop_duplicates("id") if since is not None else listed
    a._save(new, path)
    span = f" (acquired since {since:%Y-%m-%d}: {len(listed)} listed)" if since is not None else ""
    print(f"{collection}: {len(new)} items{span}" + ("" if old is None else f", {len(set(listed.id) - set(old.id))} new"), flush=True)
    rows, items = [], []
    added = listed[~listed.id.isin(old.id)] if old is not None else new.iloc[0:0]
    removed = compared[~compared.id.isin(listed.id)] if old is not None else new.iloc[0:0]
    recent = now - pd.Timedelta(days=RECENT_DAYS)
    for product in sorted(set(new["product"]) | set(removed["product"])):
        n, ad, rm = new[new["product"] == product], added[added["product"] == product], removed[removed["product"] == product]
        rows.append(dict(base, product=product, checked="ok" if old is not None else "baseline",
                         new_items=len(ad) if old is not None else "", acquired_recent=int((ad.datetime >= recent).sum()) if old is not None else "",
                         acquired_older=int((ad.datetime < recent).sum()) if old is not None else "",
                         removed=len(rm) if old is not None else "", total=len(n),
                         newest_acquired=f"{ad.datetime.max():%Y-%m-%d}" if ad.datetime.notna().any() else "",
                         oldest_acquired=f"{ad.datetime.min():%Y-%m-%d}" if ad.datetime.notna().any() else ""))
    items = [{"date": today, "vendor": COLLECTIONS[collection], "collection": collection, "product": r.product,
              "id": r.id, "acquired": f"{r.datetime:%Y-%m-%d %H:%M}" if pd.notna(r.datetime) else ""} for r in added.itertuples()]
    return rows, items


def main(collections) -> None:
    FOLDER.mkdir(parents=True, exist_ok=True)
    now, today = pd.Timestamp.now(tz="UTC"), pd.Timestamp.now().strftime("%Y-%m-%d")
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda c: check(c, now, today), collections))
    rows = pd.DataFrame([r for rs, _ in results for r in rs], columns=COLUMNS)
    items = pd.DataFrame([i for _, its in results for i in its], columns=["date", "vendor", "collection", "product", "id", "acquired"])
    history = pd.read_csv(ADDITIONS, dtype=str, keep_default_na=False) if ADDITIONS.exists() else pd.DataFrame(columns=COLUMNS)
    pd.concat([history, rows.astype(str).replace({"nan": ""})]).to_csv(ADDITIONS, index=False)
    kept = pd.read_csv(ITEMS, dtype=str, keep_default_na=False) if ITEMS.exists() else items.iloc[0:0]
    kept = pd.concat([kept, items.astype(str)])
    kept[kept.date >= f"{pd.Timestamp.now() - pd.Timedelta(days=KEEP_DAYS):%Y-%m-%d}"].to_csv(ITEMS, index=False)
    out = data_repo.folder("archive_density")
    for f in (ADDITIONS, ITEMS):
        (out / f.name).write_text(f.read_text())
    done = rows[rows.checked == "ok"]
    print(f"CSDA: {pd.to_numeric(done.new_items).sum():.0f} new items in {done.collection.nunique()} collections compared; "
          f"{rows.collection[rows.checked == 'baseline'].nunique()} first listed; "
          f"not checked: {sorted(set(rows.collection[rows.checked.isin(['failed', 'short'])])) or 'none'}", flush=True)


if __name__ == "__main__":
    main(sys.argv[1:] or list(COLLECTIONS))
