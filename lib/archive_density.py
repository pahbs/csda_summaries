"""Monthly global acquisition density for each vendor constellation, and the page that animates it.

    python lib/archive_density.py fetch hydrosat      # one vendor's months; run the vendors side by side
    python lib/archive_density.py build               # html/archive_density.html from what has been fetched

Each month is saved on its own under STORE/<vendor>/YYYY-MM.pkl, so a stopped run resumes and a monthly update only
searches the last REFRESH_MONTHS months again, for late deliveries. A month with a failed search is not saved, so it is
searched next time and never shows as empty. Failed windows are halved: busy catalogs answer HTTP 502 to long ones.
"""

from __future__ import annotations

import json
import subprocess
import shutil
import os
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np
import pandas as pd
import shapely
import shapely.wkb

import multistac
from archive_dashboard import LAND, PENDING_VENDORS, vendor_palette
import data_repo

REPO = Path(__file__).resolve().parents[1]
# Footprint stores (one outline per item) count each acquisition in every cell it covers; older point stores, only at its center.
STORE = Path(os.environ.get("ARCHIVE_DENSITY_STORE", "/explore/nobackup/people/pmontesa/multistac/global_analysis/monthly_fp"))
PAGE = REPO / "html" / "archive_density.html"
TEMPLATE = Path(__file__).with_name("archive_density_template.html")
START = "2020-01"
REFRESH_MONTHS = 3
CELL_DEG = float(os.environ.get("ARCHIVE_DENSITY_CELL", 0.5))   # map cell; SuperDove is counted on it when fetched
SIMPLIFY_DEG = 0.001   # outlines kept to about 100 m: far finer than any map cell

VENDORS = {
    "hydrosat": dict(collections=["vz-l1b"], vendor="Hydrosat", constellation="VanZyl", unit="scene",
                     guide="One scene counts once. Daytime L1B only: L2 covers the same scenes, and L1A and night scenes are left out."),
    "kuva": dict(collections=["L1B"], vendor="Kuva Space", constellation="Hyperfield", unit="capture",
                 guide="One capture counts once, from its L1B product."),
    "vantor": dict(collections=["lg01", "lg02", "lg03", "lg04", "lg05", "lg06"], vendor="Vantor", constellation="Legion", unit="strip",
                   guide="One catalog strip (Vantor catalog ID) counts once. Strips are not merged into passes: a satellite collects "
                         "strip after strip along an orbit, so merging by time would join a whole orbit into one. This is Vantor's "
                         "own catalog, so it shows what was collected, not what CSDA holds."),
    "worldview": dict(provider="vantor", collections=["wv01", "wv02", "wv03-vnir", "wv04"], vendor="Vantor", constellation="WorldView",
                      unit="strip", start="2007-09",
                      guide="One catalog strip (Vantor catalog ID) counts once, from Vantor's own catalog: WorldView-1 (from late 2007), "
                            "-2 (from late 2009), -3 (from 2014; its VNIR collection, wv03-vnir) and -4 (late 2016 to early 2019)."),
    "geoeye": dict(provider="vantor", collections=["ge01"], vendor="Vantor", constellation="GeoEye", unit="strip", start="2008-09",
                   guide="One catalog strip (Vantor catalog ID) counts once, from Vantor's own catalog (collection ge01). "
                         "GeoEye-1 has collected since late 2008."),
    "quickbird": dict(provider="vantor", collections=["qb02"], vendor="Vantor", constellation="QuickBird", unit="strip", start="2001-10",
                      guide="One catalog strip (Vantor catalog ID) counts once, from Vantor's own catalog (collection qb02). "
                            "QuickBird collected from late 2001 to early 2015."),
    "ikonos": dict(provider="vantor", collections=["ik02"], vendor="Vantor", constellation="IKONOS", unit="strip", start="2000-01",
                   guide="One catalog strip (Vantor catalog ID) counts once, from Vantor's own catalog (collection ik02). "
                         "IKONOS collected from 2000 to early 2015."),
    "pelican": dict(provider="planet", collections=["PelicanScene"], vendor="Planet", constellation="Pelican", unit="strip",
                    start="2025-01",
                    guide="One Pelican strip counts once (pl:strip_id): a pass is delivered as a run of consecutive scenes, from "
                          "Planet's own catalog. Pelican scenes start in May 2025."),
    "tanager": dict(provider="planet", collections=["TanagerScene"], vendor="Planet", constellation="Tanager", unit="strip",
                    guide="One Tanager strip counts once (pl:strip_id): a pass is delivered as a run of consecutive scenes, about four "
                          "to a strip, from Planet's own catalog."),
    "skysat": dict(provider="planet", collections=["SkySatCollect"], vendor="Planet", constellation="SkySat", unit="strip",
                   start="2014-07",
                   guide="One SkySat strip counts once (pl:strip_id): a pass is delivered as a run of collects (SkySatCollect, the "
                         "orthorectified product made from one collection), from Planet's own catalog, since July 2014."),
    # Earlier PlanetScope generations: counted like SuperDove (Planet's statistics, millions of scenes a month), each from the
    # first month of its archive; both retired in 2022, so once counted they are not asked about again (end).
    "dover": dict(provider="planet", collections=["PSScene"], vendor="Planet", constellation="Dove-R", unit="scene", stats=True,
                  instrument="PS2.SD", start="2019-03", end="2022-04",
                  guide="PlanetScope Dove-R scenes (instrument PS2.SD), counted by Planet's catalog statistics: about 2 million a "
                        "month, from March 2019 to April 2022. A scene counts in every cell it touches."),
    "doveclassic": dict(provider="planet", collections=["PSScene"], vendor="Planet", constellation="Dove-Classic", unit="scene",
                        stats=True, instrument="PS2", start="2015-08", end="2022-05",
                        guide="PlanetScope Dove-Classic scenes (instrument PS2), counted by Planet's catalog statistics: up to about "
                              "18 million a month, from August 2015 to May 2022. A scene counts in every cell it touches."),
    "superdove": dict(provider="planet", collections=["PSScene"], vendor="Planet", constellation="SuperDove", unit="scene", stats=True,
                      instrument="PSB.SD",
                      guide="PlanetScope SuperDove scenes (instrument PSB.SD), counted by Planet's catalog statistics rather than "
                            "fetched one by one: about 7 million a month. A scene counts in every cell it touches, not only the cell "
                            "at its center, so busy cells read a little higher than on the other tabs."),
    "airbus": dict(collections=["PLEIADES", "PLEIADES-NEO", "SPOT"], vendor="Airbus", constellation="Pleiades", unit="acquisition",
                   guide="One acquisition (Airbus acquisition ID) counts once, from Airbus's own catalog (OneAtlas STAC API): "
                         "what has been collected, not what CSDA holds."),
    # Public missions, from Earth Search (no login). Too many items to keep (Sentinel-2: ~450,000 tiles a month), so each month is
    # counted as it is fetched (fetch_counted) and only the counts per cell are kept.
    "sentinel2": dict(provider="earth-search", collections=["sentinel-2-l2a"], vendor="ESA", constellation="Sentinel-2", unit="pass",
                      stats=True, count_on_fetch=True, window_days=1,
                      guide="One datatake counts once: a satellite's continuous acquisition along an orbit, cut into 110 km tiles. "
                            "Sentinel-2A, 2B and 2C, Level-2A, from Earth Search (Element84)."),
    "landsat": dict(provider="earth-search", collections=["landsat-c2-l2"], vendor="USGS / NASA", constellation="Landsat 8 and 9",
                    unit="pass", stats=True, count_on_fetch=True, window_days=7, platforms=["landsat-8", "landsat-9"],
                    guide="One pass counts once: the scenes one satellite takes in a row, less than 2 minutes apart. Landsat 8 and 9, "
                          "Collection 2 Level-2, from Earth Search (Element84); Landsat 7 is left out."),
    "satellogic": dict(collections=["quickview-visual-thumb"], vendor="Satellogic", constellation="Aleph-1", unit="capture",
                       window_days=3, full_records=True,
                       guide="One capture counts once, from its thumbnail item rather than its 2 km tiles. "
                             "Product version 1 and later, as in the site notebook."),
}


def months(start: str = START, end: Optional[str] = None) -> List[str]:
    end = end or f"{pd.Timestamp.today():%Y-%m}"
    return [f"{p}" for p in pd.period_range(start, end, freq="M")]


def _search(vendor: str, first: pd.Timestamp, last: pd.Timestamp, failed: List[str]) -> List[pd.DataFrame]:
    """One date window, halved until it works or is a single day."""
    info = VENDORS[vendor]
    options = dict(compact=False, include_assets=False) if info.get("full_records") else {}
    r = multistac.search(None, f"{first:%Y-%m-%d}", f"{last:%Y-%m-%d}", {info.get("provider", vendor): info["collections"]}, progress=False, **options)
    if not (r.log["status"] == "failed").any():
        return [r.gdf] if len(r.gdf) else []
    if first >= last:
        failed.append(f"{first:%Y-%m-%d}")
        return []
    middle = first + (last - first) // 2
    return _search(vendor, first, middle, failed) + _search(vendor, middle + pd.Timedelta(days=1), last, failed)


def _points(frames: List[pd.DataFrame], vendor: str) -> pd.DataFrame:
    """What the maps need: one row per item, with its center and its outline (WKB, simplified), so any grid can be counted later."""
    columns = ["provider", "collection", "id", "acquisition_id", "sensor", "datetime", "cloud_cover", "lon", "lat", "wkb"]
    if not frames:
        return pd.DataFrame(columns=columns)
    g = pd.concat(frames, ignore_index=True).drop_duplicates("id")
    if VENDORS[vendor].get("platforms"):
        g = g[g.platform.isin(VENDORS[vendor]["platforms"])]
    if "satl:product_version" in g:
        g = g[g["satl:product_version"].astype(str).str.split(".").str[0].astype(float) >= 1]
    points = g.geometry.representative_point()
    outlines = [None if x is None or x.is_empty else shapely.wkb.dumps(x) for x in g.geometry.simplify(SIMPLIFY_DEG).values]
    return pd.DataFrame(g.drop(columns="geometry")).assign(lon=points.x.values, lat=points.y.values, wkb=outlines)[columns]


def fetch_month(vendor: str, month: str) -> Optional[pd.DataFrame]:
    """A month's items, or None if any of its searches failed."""
    first = pd.Timestamp(f"{month}-01")
    last = min(first + pd.offsets.MonthEnd(0), pd.Timestamp.today().normalize())
    step = VENDORS[vendor].get("window_days")
    frames: List[pd.DataFrame] = []
    failed: List[str] = []
    if step:
        day = first
        while day <= last:
            frames += _search(vendor, day, min(day + pd.Timedelta(days=step - 1), last), failed)
            day += pd.Timedelta(days=step)
    else:
        frames = _search(vendor, first, last, failed)
    if failed:
        print(f"{vendor} {month}: failed on {failed}", flush=True)
        return None
    return _points(frames, vendor)


def fetch(vendor: str, refresh: int = REFRESH_MONTHS, only: Optional[List[str]] = None) -> None:
    """Newest month first, so the recent archive is there soonest. `only`: these months (e.g. one year)."""
    folder = STORE / vendor
    folder.mkdir(parents=True, exist_ok=True)
    every = months(VENDORS[vendor].get("start", START))
    for month in reversed(only or every):
        path = folder / f"{month}.pkl"
        if path.exists() and month not in every[-refresh:]:
            continue
        started = time.time()
        table = fetch_month(vendor, month)
        if table is not None:
            table.to_pickle(path)
            print(f"{vendor} {month}: {len(table)} items, {time.time() - started:.0f} s", flush=True)
    print(f"{vendor} done", flush=True)


def fetch_counted(vendor: str, refresh: int = REFRESH_MONTHS, only: Optional[List[str]] = None, cell: float = CELL_DEG) -> None:
    """A public mission too large to keep item by item: each month is fetched in windows of `window_days`, counted per cell
    (each pass once per cell) and saved as STORE/<vendor>/counts/YYYY-MM.pkl (cell, n) and .json (totals). Newest month first;
    one file per month, so several runs can fetch different years at the same time (`only`)."""
    info = VENDORS[vendor]
    folder = STORE / vendor / "counts"
    folder.mkdir(parents=True, exist_ok=True)
    every = months(info.get("start", START))
    for month in reversed(only or every):
        path = folder / f"{month}.pkl"
        if path.exists() and month not in every[-refresh:] and "d" in pd.read_pickle(path):   # counted with days already
            continue
        started, failed, pairs, day_pairs, clouds = time.time(), [], [], [], []
        first = pd.Timestamp(f"{month}-01")
        last = min(first + pd.offsets.MonthEnd(0), pd.Timestamp.today().normalize())
        day, step = first, info.get("window_days", 7)
        while day <= last:
            frames = _search(vendor, day, min(day + pd.Timedelta(days=step - 1), last), failed)
            if frames:
                table = _points(frames, vendor)
                hits = _item_cells(table, cell)
                pairs.append(_footprint_pairs(table, cell, hits))
                day_pairs.append(_day_pairs(table, cell, hits))
                clouds.append(table[["acquisition_id", "cloud_cover"]])
            day += pd.Timedelta(days=step)
        if failed:
            print(f"{vendor} {month}: failed on {failed}; not saved", flush=True)
            continue
        p = pd.concat(pairs).drop_duplicates() if pairs else pd.DataFrame({"acquisition_id": [], "cell": []})
        counts = p.groupby("cell").size().rename("n").reset_index()
        d = (pd.concat(day_pairs).drop_duplicates() if day_pairs else pd.DataFrame({"day": [], "cell": []})).groupby("cell").size().rename("d")
        counts = counts.merge(d.reset_index(), on="cell", how="left")
        cloud = (pd.concat(clouds).assign(cloud_cover=lambda x: pd.to_numeric(x.cloud_cover, errors="coerce"))
                 .groupby("acquisition_id").cloud_cover.mean()) if clouds else pd.Series(dtype=float)
        counts.to_pickle(path)
        (folder / f"{month}.json").write_text(json.dumps({"n": int(len(cloud)), "clear": int((cloud <= 20).sum())}))
        print(f"{vendor} {month}: {len(cloud)} passes, {len(counts)} cells, days up to {int(counts.d.max()) if len(counts) else 0}, "
              f"{time.time() - started:.0f} s", flush=True)
    print(f"{vendor} done", flush=True)


PLANET_DATA = "https://api.planet.com/data/v1"


def _planet_session():
    import configparser
    import requests
    from stac_auth import credentials_path
    config = configparser.ConfigParser()
    config.read(credentials_path())
    session = requests.Session()
    session.auth = (config["Planet_STAC_DATA_API"]["api_key"], "")
    return session


def _planet_stats(session, filters: list, start: str, end: str, item_type: str = "PSScene", interval: str = "month") -> Dict[str, int]:
    """Counts by month (or day) from Planet's stats endpoint, retried when Planet asks to slow down."""
    body = {"item_types": [item_type], "interval": interval, "filter": {"type": "AndFilter", "config": [
        {"type": "DateRangeFilter", "field_name": "acquired", "config": {"gte": f"{start}-01T00:00:00Z", "lte": f"{end}T23:59:59Z"}}] + filters}}
    import requests
    for attempt in range(8):
        try:
            r = session.post(f"{PLANET_DATA}/stats", json=body, timeout=120)
        except requests.exceptions.RequestException:   # a dropped or timed-out connection: wait and try again
            time.sleep(min(120, 5 * 2 ** attempt))
            continue
        if r.status_code in (429, 500, 502, 503, 504):
            time.sleep(min(60, 2 ** attempt))
            continue
        r.raise_for_status()
        return {b["start_time"][:10 if interval == "day" else 7]: int(b["count"]) for b in r.json().get("buckets", [])}
    raise RuntimeError("Planet stats kept failing")


def _planet_filter(vendor: str) -> list:
    """A counted PlanetScope store's instrument (SuperDove PSB.SD, Dove-R PS2.SD, Dove-Classic PS2), as a stats filter."""
    return [{"type": "StringInFilter", "field_name": "instrument", "config": [VENDORS[vendor]["instrument"]]}]


def _counted_already(vendor: str, done_path: Path) -> bool:
    """A retired constellation (an `end` month) whose cells are all counted: nothing new to ask Planet about."""
    return bool(VENDORS[vendor].get("end")) and done_path.exists() and bool(json.loads(done_path.read_text()).get("complete"))


def land_cells(cell: float = CELL_DEG) -> List[int]:
    """Cells touching land (and a little around it), numbered as on the page: row * columns + column."""
    import geopandas as gpd
    from shapely.geometry import box
    land = gpd.read_file(gpd.datasets.get_path("naturalearth_lowres")).geometry.unary_union.buffer(min(cell / 2, 0.5))
    columns, rows = int(360 / cell), int(180 / cell)
    r, c = np.divmod(np.arange(rows * columns), columns)
    boxes = shapely.box(-180 + c * cell, 90 - (r + 1) * cell, -180 + (c + 1) * cell, 90 - r * cell)
    shapely.prepare(land)
    return [int(i) for i in np.flatnonzero(shapely.intersects(land, boxes))]


def _save(table: pd.DataFrame, path: Path) -> None:
    """Write beside the file, then rename: a failed write leaves the old file whole (on 19 Nov one left cells.pkl empty)."""
    tmp = path.with_name(path.name + ".tmp")
    table.to_pickle(tmp)
    os.replace(tmp, path)


def _save_text(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


def fetch_stats(vendor: str = "superdove", refresh: int = REFRESH_MONTHS, workers: int = 3, cell: float = CELL_DEG) -> None:
    """SuperDove, Dove-R, Dove-Classic: monthly counts per land cell from Planet's stats, one request per land cell (about 96,000
    at 0.5 degrees) for the whole archive.
    Saved as STORE/<vendor>/cells.pkl (cell, month, n) and totals.json; later runs ask only for the last `refresh` months.
    A store with days counted (cells_days.pkl: SuperDove) asks by day instead and saves both from the same requests: the
    days summed by month are Planet's monthly counts exactly, and the days with scenes are cells_days.pkl's d (so the
    separate `days` pass, fetch_stats_days, is only needed to count a store's days for the first time)."""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    folder = STORE / vendor
    folder.mkdir(parents=True, exist_ok=True)
    path, done_path = folder / "cells.pkl", folder / "cells_done.json"
    every = months(VENDORS[vendor].get("start", START))
    old = pd.read_pickle(path) if path.exists() else pd.DataFrame(columns=["cell", "month", "n"])
    if _counted_already(vendor, done_path) and (folder / "totals.json").exists():
        print(f"{vendor}: retired in {VENDORS[vendor]['end']} and counted; nothing to refresh", flush=True)
        return
    complete = done_path.exists() and json.loads(done_path.read_text()).get("complete")
    start = every[-refresh] if complete else every[0]
    end = f"{pd.Timestamp.today():%Y-%m-%d}"
    done = set() if complete else set(json.loads(done_path.read_text()).get("cells", [])) if done_path.exists() else set()
    instrument = _planet_filter(vendor)
    session = _planet_session()
    columns = int(360 / cell)
    days_path, days_done_path = folder / "cells_days.pkl", folder / "cells_days_done.json"
    with_days = days_path.exists()
    old_days = pd.read_pickle(days_path) if with_days else None

    def one(c):
        r, k = divmod(c, columns)
        lon, lat = -180 + k * cell, 90 - r * cell
        ring = [[lon, lat], [lon + cell, lat], [lon + cell, lat - cell], [lon, lat - cell], [lon, lat]]
        geo = [{"type": "GeometryFilter", "field_name": "geometry", "config": {"type": "Polygon", "coordinates": [ring]}}]
        if not with_days:
            return c, _planet_stats(session, instrument + geo, start, end), {}
        by_day = pd.Series(_planet_stats(session, instrument + geo, start, end, interval="day"), dtype="int64")
        by_day = by_day[by_day > 0]
        by_month = by_day.groupby(by_day.index.str[:7])
        return c, by_month.sum().to_dict(), by_month.size().to_dict()

    todo = [c for c in land_cells(cell) if c not in done]
    print(f"{vendor}: {len(todo)} cells to count from {start}", flush=True)
    new, new_days, started = [], [], time.time()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for i, future in enumerate(as_completed([pool.submit(one, c) for c in todo]), 1):
            c, counts, days = future.result()
            new += [(c, m, n) for m, n in counts.items() if n]
            new_days += [(c, m, d) for m, d in days.items()]
            done.add(c)
            if i % 500 == 0 or i == len(todo):   # checkpoint, so a stopped run resumes
                table = pd.concat([old[~(old.month >= start)] if complete else old, pd.DataFrame(new, columns=["cell", "month", "n"])])
                _save(table.drop_duplicates(["cell", "month"], keep="last"), path)
                if with_days:
                    table = pd.concat([old_days[~(old_days.month >= start)] if complete else old_days,
                                       pd.DataFrame(new_days, columns=["cell", "month", "d"])])
                    _save(table.drop_duplicates(["cell", "month"], keep="last"), days_path)
                _save_text(done_path, json.dumps({"complete": i == len(todo) or complete, "cells": [] if i == len(todo) else sorted(done)}))
                print(f"{vendor}: {i} of {len(todo)} cells, {time.time() - started:.0f} s", flush=True)
    totals = {m: {"n": n} for m, n in _planet_stats(session, instrument, every[0], end).items()}
    clear = _planet_stats(session, instrument + [{"type": "RangeFilter", "field_name": "cloud_cover", "config": {"lte": 0.2}}], every[0], end)
    for m, n in clear.items():
        totals.setdefault(m, {"n": 0})["clear"] = n
    (folder / "totals.json").write_text(json.dumps(totals))
    if with_days:
        _save_text(days_done_path, json.dumps({"complete": True, "cells": []}))
    print(f"{vendor} done" + (" (with days)" if with_days else ""), flush=True)


def fetch_stats_days(vendor: str = "superdove", workers: int = 3, cell: float = CELL_DEG, refresh: int = REFRESH_MONTHS) -> None:
    """SuperDove: days with at least one scene, per land cell and month, from Planet's stats by day (one request per cell for
    the whole period). Saved as STORE/<vendor>/cells_days.pkl (cell, month, d); resumes from cells_days_done.json. Once every cell
    is counted, a run counts the last `refresh` months again at every cell (catalogs add scenes late; new months appear)."""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    folder = STORE / vendor
    path, done_path = folder / "cells_days.pkl", folder / "cells_days_done.json"
    if _counted_already(vendor, done_path):
        print(f"{vendor} days: retired in {VENDORS[vendor]['end']} and counted; nothing to refresh", flush=True)
        return
    start, end = VENDORS[vendor].get("start", START), f"{pd.Timestamp.today():%Y-%m-%d}"
    old = pd.read_pickle(path) if path.exists() else pd.DataFrame(columns=["cell", "month", "d"])
    status = json.loads(done_path.read_text()) if done_path.exists() else {}
    done = set(status.get("cells", []))
    if status.get("complete") or status.get("refresh_from"):   # all counted: the recent months again, at every cell
        start = status.get("refresh_from") or months(start)[-refresh]   # a month (YYYY-MM), as _planet_stats expects
        done = set(status.get("cells", [])) if status.get("refresh_from") else set()   # a stopped refresh resumes
    instrument = _planet_filter(vendor)
    session, columns = _planet_session(), int(360 / cell)

    def one(c):
        r, k = divmod(c, columns)
        lon, lat = -180 + k * cell, 90 - r * cell
        ring = [[lon, lat], [lon + cell, lat], [lon + cell, lat - cell], [lon, lat - cell], [lon, lat]]
        geo = [{"type": "GeometryFilter", "field_name": "geometry", "config": {"type": "Polygon", "coordinates": [ring]}}]
        by_day = _planet_stats(session, instrument + geo, start, end, interval="day")
        months_ = pd.Series([d[:7] for d, n in by_day.items() if n])
        return c, months_.value_counts().to_dict()

    todo = [c for c in land_cells(cell) if c not in done]
    print(f"{vendor} days: {len(todo)} cells to count", flush=True)
    new, started = [], time.time()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for i, future in enumerate(as_completed([pool.submit(one, c) for c in todo]), 1):
            c, by_month = future.result()
            new += [(c, m, d) for m, d in by_month.items()]
            done.add(c)
            if i % 500 == 0 or i == len(todo):   # checkpoint, so a stopped run resumes
                _save(pd.concat([old, pd.DataFrame(new, columns=["cell", "month", "d"])]).drop_duplicates(["cell", "month"], keep="last"), path)
                refreshing = start != VENDORS[vendor].get("start", START) and i < len(todo)
                _save_text(done_path, json.dumps({"complete": i == len(todo), "cells": [] if i == len(todo) else sorted(done),
                                                  **({"refresh_from": start} if refreshing else {})}))
                print(f"{vendor} days: {i} of {len(todo)} cells, {time.time() - started:.0f} s", flush=True)
    print(f"{vendor} days done", flush=True)


EARTH_SEARCH = "https://earth-search.aws.element84.com/v1/search"
PLATFORMS = {"landsat": ["landsat-8", "landsat-9"], "sentinel2": ["sentinel-2a", "sentinel-2b", "sentinel-2c"]}
FIRST_LOOK_PLANET = Path("/explore/nobackup/people/pmontesa/multistac/first_look_cache/planet/results.pkl")


def fetch_satellites(vendor: str, workers: int = 4, refresh: int = REFRESH_MONTHS) -> None:
    """Which satellites collected each month, for the counted stores (no item list to read sensors from). Saved as
    STORE/<vendor>/satellites.json {month: {satellite: catalog items}}; the page counts satellites from it, not items.
    Only the last `refresh` months are asked again (the whole history when there is no file yet); older months are kept.
    Landsat / Sentinel-2: Earth Search item counts per platform. SuperDove: Planet's stats per satellite ID (PSB.SD); the
    IDs to ask about are those already seen (this file, the first look's Planet results), and a month whose satellites
    add up to fewer scenes than its total is reported, as some satellite is then missing from the list."""
    from concurrent.futures import ThreadPoolExecutor
    import requests
    every, end = months(VENDORS[vendor].get("start", START)), f"{pd.Timestamp.today():%Y-%m-%d}"
    path = STORE / vendor / "satellites.json"
    kept = json.loads(path.read_text()).get("months", {}) if path.exists() else {}
    recent = every[-refresh:] if kept else every
    out: Dict[str, Dict[str, int]] = {m: ({} if m in recent else dict(kept.get(m, {}))) for m in every}
    if vendor in PLATFORMS:
        def one(job):
            month, platform = job
            first = pd.Timestamp(f"{month}-01")
            span = f"{first:%Y-%m-%d}T00:00:00Z/{first + pd.offsets.MonthEnd(0):%Y-%m-%d}T23:59:59Z"
            body = {"collections": VENDORS[vendor]["collections"], "datetime": span, "query": {"platform": {"eq": platform}}, "limit": 1}
            for attempt in range(6):
                try:
                    r = requests.post(EARTH_SEARCH, json=body, timeout=120)
                    if r.ok:
                        j = r.json()
                        return month, platform, int(j.get("numberMatched", j.get("context", {}).get("matched", 0)))
                except requests.exceptions.RequestException:
                    pass
                time.sleep(2 ** attempt)
            raise RuntimeError(f"Earth Search count failed for {month} {platform}")
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for month, platform, n in pool.map(one, [(m, p) for m in recent for p in PLATFORMS[vendor]]):
                if n:
                    out[month][platform] = n
    elif vendor == "superdove":
        ids = set(json.loads(path.read_text()).get("ids", [])) if path.exists() else set()
        if FIRST_LOOK_PLANET.exists():
            seen = pd.read_pickle(FIRST_LOOK_PLANET)
            seen = seen[seen.collection.eq("PSScene")] if "collection" in seen else seen.iloc[0:0]   # Tanager and Pelican IDs are not SuperDoves
            ids |= {s[3:] for s in seen.get("sensor", pd.Series(dtype=str)).astype(str) if s.startswith("PS-")}
        instrument = _planet_filter(vendor)
        session = _planet_session()
        one = lambda sat: (sat, _planet_stats(session, instrument + [{"type": "StringInFilter", "field_name": "satellite_id",
                                                                        "config": [sat]}], recent[0], end))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for sat, counts in pool.map(one, sorted(ids)):
                for month, n in counts.items():
                    if n and month in recent:
                        out[month][sat] = n
        totals = json.loads((STORE / vendor / "totals.json").read_text())
        short = {m: (sum(out[m].values()), totals[m]["n"]) for m in every if m in totals and sum(out[m].values()) < totals[m]["n"]}
        if short:
            print(f"{vendor}: months whose listed satellites miss some scenes (listed, total): {short}", flush=True)
    else:
        raise ValueError(f"{vendor}: satellites come from the stored items, nothing to fetch")
    seen = sorted({s for m in out.values() for s in m})
    path.write_text(json.dumps({"months": out, **({"ids": seen} if vendor == "superdove" else {})}))
    print(f"{vendor}: {len(seen)} satellites, {sum(bool(v) for v in out.values())} months; saved {path}", flush=True)


# Page tabs: one per vendor; a vendor's constellations are groups within it, shown one at a time or together.
# (label, store, catalog collections or None for all)
TABS = [("hydrosat", [("VanZyl", "hydrosat", None)]),
        ("kuva", [("Hyperfield", "kuva", None)]),
        ("planet", [("SuperDove", "superdove", None), ("Pelican", "pelican", None), ("Tanager", "tanager", None),
                    ("SkySat", "skysat", None), ("Dove-R", "dover", None), ("Dove-Classic", "doveclassic", None)]),
        ("satellogic", [("Aleph-1", "satellogic", None)]),
        ("vantor", [("Legion", "vantor", None), ("WorldView-1", "worldview", {"wv01"}), ("WorldView-2", "worldview", {"wv02"}), ("WorldView-3", "worldview", {"wv03-vnir"}), ("WorldView-4", "worldview", {"wv04"}),
                    ("GeoEye-1", "geoeye", None), ("QuickBird", "quickbird", None), ("IKONOS", "ikonos", None)]),
        ("airbus", [("Pleiades", "airbus", {"PLEIADES"}), ("Pleiades Neo", "airbus", {"PLEIADES-NEO"}), ("SPOT 6/7", "airbus", {"SPOT"})]),
        ("landsat", [("Landsat 8 and 9", "landsat", None)]),
        ("sentinel2", [("Sentinel-2", "sentinel2", None)])]
COMBINED = {"vantor": [("WorldView-2 and 3", ["WorldView-2", "WorldView-3"]), ("All constellations", None)],
            "airbus": [("All constellations", None)]}


def _tables(store: str, collections) -> Dict[str, pd.DataFrame]:
    """Each fetched month of a store, kept to the given catalog collections."""
    out = {}
    for path in sorted((STORE / store).glob("*.pkl")):
        table = pd.read_pickle(path)
        if collections is not None:
            table = table[table["collection"].isin(collections)] if "collection" in table else table.iloc[0:0]
        out[path.stem] = table
    return out


def _item_cells(table: pd.DataFrame, cell: float) -> pd.DataFrame:
    """Every (row of `table`, cell) where the row's outline touches the cell (`row` is the position in `table`).

    Each item outline is tested against the cells of its bounding box. (Rasterizing with all_touched and an adding merge, as
    at first, counted a cell along a polygon's edge several times.)"""
    ok = table.wkb.notna().values
    rows_in = np.nonzero(ok)[0]
    shapes = shapely.from_wkb(table.wkb.values[ok])
    keep = ~(pd.isna(shapes) | shapely.is_empty(shapes))
    shapes, rows_in = shapes[keep], rows_in[keep]
    if not len(shapes):
        return pd.DataFrame({"row": np.array([], int), "cell": np.array([], int)})
    bounds = shapely.bounds(shapes)
    wraps = (bounds[:, 2] - bounds[:, 0]) > 180   # across the antimeridian: move the western part east by 360°
    if wraps.any():
        shapes[wraps] = [shapely.transform(g, lambda xy: np.where(xy[:, :1] < 0, xy + [360, 0], xy)) for g in shapes[wraps]]
    columns, rows = int(round(360 / cell)), int(round(180 / cell))
    b = shapely.bounds(shapes)
    c0, c1 = [np.floor((b[:, k] + 180) / cell).astype(int).clip(0, 2 * columns - 1) for k in (0, 2)]   # up to 540° east
    r0, r1 = [np.floor((90 - b[:, k]) / cell).astype(int).clip(0, rows - 1) for k in (3, 1)]
    nc, n = c1 - c0 + 1, (c1 - c0 + 1) * (r1 - r0 + 1)
    which = np.repeat(np.arange(len(shapes)), n)                  # every (outline, cell of its bounding box) pair
    k = np.arange(n.sum()) - np.repeat(np.cumsum(n) - n, n)
    r, c = r0[which] + k // nc[which], c0[which] + k % nc[which]
    shapely.prepare(shapes)
    hit = shapely.intersects(shapes[which], shapely.box(-180 + c * cell, 90 - (r + 1) * cell, -180 + (c + 1) * cell, 90 - r * cell))
    return pd.DataFrame({"row": rows_in[which[hit]], "cell": r[hit] * columns + c[hit] % columns})   # east of 180° folded back


def _days(table: pd.DataFrame) -> np.ndarray:
    return pd.to_datetime(table["datetime"], utc=True, errors="coerce").dt.strftime("%Y-%m-%d").values


def _footprint_pairs(table: pd.DataFrame, cell: float, hits: Optional[pd.DataFrame] = None) -> pd.DataFrame:
    """Every (acquisition, cell) pair where one of the acquisition's items touches the cell, once each. An acquisition's items
    are not joined first: a cell is touched by the joined outline exactly when one of its items touches it."""
    hits = _item_cells(table, cell) if hits is None else hits
    return pd.DataFrame({"acquisition_id": table.acquisition_id.astype(str).values[hits.row.values], "cell": hits.cell.values}).drop_duplicates()


def _day_pairs(table: pd.DataFrame, cell: float, hits: Optional[pd.DataFrame] = None) -> pd.DataFrame:
    """Every (day, cell) pair with an acquisition touching the cell that day (UTC), once each."""
    hits = _item_cells(table, cell) if hits is None else hits
    return pd.DataFrame({"day": _days(table)[hits.row.values], "cell": hits.cell.values}).drop_duplicates()


def _footprint_counts(table: pd.DataFrame, cell: float) -> pd.Series:
    """How many acquisitions cover each cell: each acquisition counts once in every cell any of its items touches."""
    pairs = _footprint_pairs(table, cell)
    return pairs.groupby("cell").size().sort_index() if len(pairs) else pd.Series(dtype=int)


def _group(name: str, tables: Dict[str, pd.DataFrame], every: List[str], cell: float) -> dict:
    """For each month, the cells with acquisitions and how many, plus the month's totals."""
    columns, frames, days, totals = int(360 / cell), [], [], []
    for month in every:
        table = tables.get(month)
        if table is None or not len(table):
            frames.append([]); days.append([]); totals.append({"month": month, "n": 0, "cells": 0, "sensors": {}, "clear": 0})
            continue
        if "wkb" in table and table.wkb.notna().any():
            hits = _item_cells(table, cell)
            counts = _footprint_pairs(table, cell, hits).groupby("cell").size()
            days.append([int(v) for pair in _day_pairs(table, cell, hits).groupby("cell").size().items() for v in pair])
        else:   # an older point store: each acquisition at its center only
            days.append([])
            col = ((table.lon + 180) / cell).astype(int).clip(0, columns - 1)
            row = ((90 - table.lat) / cell).astype(int).clip(0, int(180 / cell) - 1)
            counts = table.assign(cell=row * columns + col).drop_duplicates(["acquisition_id", "cell"]).groupby("cell").size()
        acqs = table.drop_duplicates("acquisition_id")
        frames.append([int(v) for pair in counts.items() for v in pair])
        totals.append({"month": month, "n": int(len(acqs)), "cells": int(counts.size),
                       "sensors": {str(k): int(v) for k, v in acqs.sensor.value_counts().sort_index().items()},
                       "clear": int((pd.to_numeric(acqs.cloud_cover, errors="coerce") <= 20).sum())})
    return {"constellation": name, "frames": frames, "days": days, "totals": totals}


def _stats_tables(store: str) -> Optional[dict]:
    """A counted store (SuperDove): cell counts by month and the monthly totals, once the counting has finished."""
    folder = STORE / store
    sats_path = folder / "satellites.json"   # fetch_satellites
    sats = {"satellites": json.loads(sats_path.read_text())["months"]} if sats_path.exists() else {}
    counted = sorted((folder / "counts").glob("*.pkl")) if (folder / "counts").exists() else []
    if counted:   # fetch_counted: a file per month
        cells = pd.concat([pd.read_pickle(f).assign(month=f.stem) for f in counted], ignore_index=True)
        keep = ["cell", "month", "n"] + (["d"] if "d" in cells else [])
        return {"cells": cells[keep], "totals": {f.stem: json.loads(f.with_suffix(".json").read_text()) for f in counted}, **sats}
    if not (folder / "totals.json").exists() or not (folder / "cells.pkl").exists():
        return None
    cells = pd.read_pickle(folder / "cells.pkl")
    days_done = folder / "cells_days_done.json"
    if (folder / "cells_days.pkl").exists() and days_done.exists() and json.loads(days_done.read_text()).get("complete"):
        # fetch_stats_days: days with a scene, per cell and month (only once every cell is counted, or the map would look empty)
        cells = cells.merge(pd.read_pickle(folder / "cells_days.pkl"), on=["cell", "month"], how="left")
    return {"cells": cells, "totals": json.loads((folder / "totals.json").read_text()), **sats}


def _with_days(rows: Optional[pd.DataFrame]) -> Optional[pd.DataFrame]:
    """The rows whose days are counted (a store being counted, or months counted before days were added, have none)."""
    return None if rows is None else rows[rows.d.notna()]


def _stats_group(name: str, counted: dict, every: List[str]) -> dict:
    by_month = {m: g for m, g in counted["cells"].groupby("month")}
    frames = [[int(v) for pair in zip(by_month[m].cell, by_month[m].n) for v in pair] if m in by_month else [] for m in every]
    days = True if "d" in counted["cells"] else None
    sats = counted.get("satellites", {})   # fetch_satellites: which satellites collected each month (none yet: not shown)
    totals = [{"month": m, "n": counted["totals"].get(m, {}).get("n", 0), "cells": len(frames[i]) // 2, "sensors": {},
               "clear": counted["totals"].get(m, {}).get("clear", 0), **({"sats": sorted(sats.get(m, {}))} if sats else {})}
              for i, m in enumerate(every)]
    out = {"constellation": name, "frames": frames, "totals": totals}
    if days is not None:   # days per cell, where counted (rows of months counted before days were added have none)
        out["days"] = [[int(v) for pair in zip(g.cell, g.d) for v in pair] if (g := _with_days(by_month.get(m))) is not None else []
                       for m in every]
    return out


def _slug(text: str) -> str:
    """A data file name from a group name: lower case, letters and digits, "-" between (SPOT 6/7 -> spot-6-7)."""
    import re
    import unicodedata
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")


def tab(key: str, groups, cell: float = CELL_DEG) -> Optional[dict]:
    """One vendor: its groups share a month axis, from the earliest month fetched for any of them."""
    loaded = [(name, store, _stats_tables(store) if VENDORS[store].get("stats") else _tables(store, collections))
              for name, store, collections in groups]
    loaded = [(n, s, t) for n, s, t in loaded if t is not None]
    fetched = [m for _, s, t in loaded for m in (t["totals"] if VENDORS[s].get("stats") else t)]
    if not fetched or not any(VENDORS[s].get("stats") or any(len(x) for x in t.values()) for _, s, t in loaded):
        return None
    # the axis starts where the stores are meant to start, so months not fetched yet show as such, not as missing
    # (stores with data only: a constellation not fetched yet, such as one waiting for catalog access, does not stretch the axis)
    every = months(min([min(fetched)] + [VENDORS[s].get("start", START) for _, s, t in loaded
                                         if VENDORS[s].get("stats") or any(len(x) for x in t.values())]), max(fetched))
    out = []
    for name, store, tables in loaded:
        info = VENDORS[store]
        if info.get("stats"):
            g = _stats_group(name, tables, every)
            start = info.get("start", START)
            if info.get("count_on_fetch"):   # counted a month at a time, several years at once: mark the months not counted yet
                wanted = [m for m in every if m >= start]
                for m in g["totals"]:
                    m["pending"] = m["month"] >= start and m["month"] not in tables["totals"]
                done = sum(m in tables["totals"] for m in wanted)
                if done < len(wanted):
                    g["progress_note"] = f"{done} of {len(wanted)} months counted so far; the rest are being added."
            g["lazy"] = g["counted"] = True   # large: the page loads its frames only when it is picked
            g["count_note"] = ("Each pass counts once in every square its footprint touches." if info.get("count_on_fetch")
                               else "Each scene counts in every square it touches, from Planet's catalog statistics.")
        elif not any(len(x) for x in tables.values()):
            continue
        else:
            g, start = _group(name, tables, every, cell), min(tables)
            g["footprints"] = any("wkb" in x and x.wkb.notna().any() for x in tables.values() if len(x))
            g["lazy"] = cell < 1.5   # fine grids are large: each constellation loads when it is picked
        g.update(key=_slug(f"{key}-{name}"), unit=info["unit"], guide=info["guide"], collections=info["collections"],
                 first=next(m["month"] for m in g["totals"] if m["n"]), fetched_from=start, planned_from=info.get("start", START),
                 complete=start <= info.get("start", START) and not g.get("progress_note"))
        out.append(g)
    base = list(out)   # combinations are summed in the page from the constellations, so the data are not stored twice
    for name, members in COMBINED.get(key, []):
        parts = [g for g in base if members is None or g["constellation"] in members]
        if len(parts) < 2:
            continue
        out.append({"constellation": name, "parts": [p["constellation"] for p in parts], "key": _slug(f"{key}-{name}"),
                    "unit": parts[0]["unit"], "guide": f"{', '.join(p['constellation'] for p in parts)} together, each strip counted once.",
                    "collections": [c for p in parts for c in p["collections"]], "first": min(p["first"] for p in parts),
                    "fetched_from": max(p["fetched_from"] for p in parts), "planned_from": min(p["planned_from"] for p in parts),
                    "complete": all(p["complete"] for p in parts)})
    vendor = VENDORS[groups[0][1]]["vendor"]
    palette = vendor_palette(vendor)
    for g in out:
        c = CELL_DEG if g.get("counted") else cell   # Planet's statistics: the grid they were counted on (CELL_DEG)
        g.update(vendor=vendor, cell=c, columns=int(360 / c), partial=f"{pd.Timestamp.today():%Y-%m}", palette=palette)
    return {"key": key, "vendor": vendor, "palette": palette, "groups": out}


def pending_tabs(have_vendors) -> List[dict]:
    """A placeholder tab for each vendor whose catalog access is not in place yet (archive_dashboard.PENDING_VENDORS)."""
    return [dict(key=k, vendor=v["vendor"], palette=vendor_palette(v["vendor"]), pending=True, catalog=v["catalog"],
                 groups=[dict(constellation=c) for c in v["constellations"]])
            for k, v in PENDING_VENDORS.items() if v["vendor"] not in set(have_vendors)]


def _delta(frame: List[int]) -> List[int]:
    """[cell, n, cell, n, ...] sorted by cell, each cell stored as the step from the one before: small numbers, a smaller file."""
    pairs, out, previous = sorted(zip(frame[::2], frame[1::2])), [], 0
    for c, n in pairs:
        out += [c - previous, n]
        previous = c
    return out


def _write_years(folder: Path, key: str, months: List[str], frames: list, days: Optional[list]) -> List[str]:
    """A constellation's monthly frames as <key>/<year>.json, so no file nears GitHub's 100 MB limit as the archive grows.
    Files from an earlier build (and the single <key>.json of before) are removed first. Returns the years, in order."""
    assert len(frames) == len(months) and (days is None or len(days) == len(months)), key
    out = folder / key
    out.mkdir(parents=True, exist_ok=True)
    for old in list(out.glob("*.json")) + [folder / f"{key}.json"]:
        old.unlink(missing_ok=True)
    years = sorted({m[:4] for m in months})
    for year in years:
        idx = [i for i, m in enumerate(months) if m[:4] == year]
        part = {"delta": True, "frames": [frames[i] for i in idx]}
        if days is not None:
            part["days"] = [days[i] for i in idx]
        (out / f"{year}.json").write_text(json.dumps(part, separators=(",", ":")))
    return years


def order_tabs(tabs: List[dict]) -> List[dict]:
    """As on the Archive First Look: commercial vendors by name, then those pending, then the civil missions at the far right."""
    group = lambda t: 2 if t["vendor"] in PUBLIC else 1 if t.get("pending") else 0
    return sorted(tabs, key=lambda t: (group(t), t["vendor"].lower() if group(t) < 2 else ""))   # civil keep their order (Landsat, Sentinel-2)


def build(page: Path = PAGE, cell: float = CELL_DEG, data_dir: Optional[Path] = None,
          data_base: str = data_repo.DATA_URL + "archive_density/") -> Path:
    """The page. Large frames go to `data_dir` (default: the data repository), read by the page from `data_base`."""
    tabs = [t for t in (tab(k, g, cell) for k, g in TABS) if t]
    tabs = order_tabs(tabs + pending_tabs(t["vendor"] for t in tabs))
    lazy_dir = data_dir or data_repo.folder("archive_density")
    # every timeline starts at the same month, the earliest of all: a tab whose months start later is led by empty months
    # (added to the totals here; the page adds them to the frames read from the data files, `lead`)
    axis0 = min(g["totals"][0]["month"] for t in tabs for g in t["groups"] if g.get("totals"))
    for t in tabs:
        for g in t["groups"]:
            if not g.get("totals"):   # a combination (summed in the page) or a pending tab
                continue
            lead = months(axis0, g["totals"][0]["month"])[:-1]
            if g.get("lazy"):   # frames in their own files, one per year, read by the page when this constellation is picked
                frames = [_delta(f) for f in g.pop("frames")]
                days = [_delta(f) for f in g.pop("days")] if g.get("days") is not None else None   # days with an acquisition
                if days is not None:
                    g["has_days"] = True
                g["years"] = _write_years(lazy_dir, g["key"], [m["month"] for m in g["totals"]], frames, days)
                g["lead"] = len(lead)
            else:
                g["frames"] = [[] for _ in lead] + g["frames"]
                if g.get("days") is not None:
                    g["days"] = [[] for _ in lead] + g["days"]
            blank = dict(n=0, cells=0, sensors={}, clear=0, **({"sats": []} if "sats" in g["totals"][0] else {}))
            g["totals"] = [dict(blank, month=m) for m in lead] + g["totals"]
    data = json.dumps({"tabs": tabs, "land": LAND.read_text(encoding="utf-8").strip(), "updated": f"{pd.Timestamp.today():%-d %b %Y}",
                       "data_base": data_base}, separators=(",", ":"))
    page.write_text(TEMPLATE.read_text(encoding="utf-8").replace("/*DATA*/null", data.replace("</", "<\\/")), encoding="utf-8")
    if (WITHHELD / "HIDDEN").exists():   # withheld: the rebuild stays withheld (the full page is kept again)
        (WITHHELD / "HIDDEN").unlink()
        hide_commercial(page)
    print(page, f"{page.stat().st_size / 1e6:.1f} MB",
          [f"{g['constellation']}: {sum(m['n'] for m in g['totals'])}" for t in tabs for g in t["groups"] if "totals" in g])
    return page


PUBLIC = {"USGS / NASA", "ESA"}          # affiliations shown even while commercial data is withheld
WITHHELD = STORE / "withheld"             # commercial data files and the full page, while withheld


def _commercial(tab: dict) -> bool:
    return tab["vendor"] not in PUBLIC and not tab.get("pending")


def _page_data(page: Path):
    html = page.read_text(encoding="utf-8")
    tag = '<script type="application/json" id="data">'
    i = html.index(tag) + len(tag)
    j = html.index("</script>", i)
    return html, i, j, json.loads(html[i:j].replace("<\\/", "</"))


def hide_commercial(page: Path = PAGE) -> None:
    """Withhold commercial data: their tabs become greyed placeholders in the page (the full page is kept in WITHHELD), and their
    data files move out of the data repository into WITHHELD. Public tabs (Landsat, Sentinel-2) are unchanged."""
    WITHHELD.mkdir(parents=True, exist_ok=True)
    html, i, j, data = _page_data(page)
    if not (WITHHELD / "HIDDEN").exists():
        (WITHHELD / "archive_density_full.html").write_text(html, encoding="utf-8")
    keys = set()
    for k, t in enumerate(data["tabs"]):
        if _commercial(t) and not t.get("hidden"):
            keys |= {g["key"] for g in t["groups"] if g.get("key")}
            data["tabs"][k] = {"vendor": t["vendor"], "palette": t["palette"], "hidden": True,
                               "groups": [{"constellation": g["constellation"]} for g in t["groups"] if not g.get("parts")]}
    page.write_text(html[:i] + json.dumps(data, separators=(",", ":")).replace("</", "<\\/") + html[j:], encoding="utf-8")
    folder = data_repo.folder("archive_density")
    for key in keys:   # <key>/ (one file per year), or <key>.json from before the split
        for name in (key, f"{key}.json"):
            if (folder / name).exists():
                shutil.rmtree(WITHHELD / name, ignore_errors=True)
                shutil.move(str(folder / name), str(WITHHELD / name))
    (WITHHELD / "HIDDEN").write_text(json.dumps(sorted(keys)))
    print(f"commercial data withheld: {len(keys)} groups; page and data repository updated (not pushed)")


def show_commercial(page: Path = PAGE) -> None:
    """Undo hide_commercial: the full page and the commercial data files come back."""
    if not (WITHHELD / "HIDDEN").exists():
        print("nothing withheld"); return
    folder = data_repo.folder("archive_density")
    for f in WITHHELD.iterdir():   # each group's folder (or older single file); not the full page or the HIDDEN mark
        if f.name not in ("archive_density_full.html", "HIDDEN"):
            shutil.move(str(f), str(folder / f.name))
    shutil.move(str(WITHHELD / "archive_density_full.html"), str(page))
    (WITHHELD / "HIDDEN").unlink()
    print("commercial data shown again; page and data repository updated (not pushed)")


def _publish(message: str) -> None:
    """Push the data repository, then commit and push the page alone."""
    data_repo.push(message)
    repo = Path(__file__).resolve().parents[1]
    subprocess.run(["git", "-C", str(repo), "add", str(PAGE)], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", f"Archive density page: {message}"], check=True)
    subprocess.run(["git", "-C", str(repo), "push", "-q", "origin", "master"], check=True)
    print("pushed")


if __name__ == "__main__":
    if sys.argv[1] == "commercial":   # commercial hide | show [--push]: withhold commercial tabs and data, or bring them back
        hide_commercial() if sys.argv[2] == "hide" else show_commercial()
        if "--push" in sys.argv:
            _publish("commercial data " + ("withheld" if sys.argv[2] == "hide" else "shown again"))
        sys.exit(0)
    if sys.argv[1] == "days":   # days superdove|dover|doveclassic: days with a scene per cell, from Planet's stats by day
        fetch_stats_days(sys.argv[2])
    elif sys.argv[1] == "satellites":   # satellites superdove|landsat|sentinel2: which satellites collected each month
        fetch_satellites(sys.argv[2])
    elif sys.argv[1] == "fetch":   # fetch <vendor> [year or YYYY-MM ...]: only those (counted stores; several runs in parallel)
        v, years = sys.argv[2], sys.argv[3:]
        if VENDORS[v].get("count_on_fetch"):
            fetch_counted(v, only=[m for m in months(VENDORS[v].get("start", START)) if not years or m[:4] in years or m in years])
        elif VENDORS[v].get("stats"):
            fetch_stats(v)
        else:
            fetch(v, only=[m for m in months(VENDORS[v].get("start", START)) if m[:4] in years or m in years] if years else None)
    else:
        build()
