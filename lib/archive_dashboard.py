"""The archive first-look dashboard: one tab per vendor constellation, the same layout in every tab.

Each multistac_site_analysis_<vendor>.ipynb ends with

    archive_dashboard.publish('kuva', dash.gdf, sites, SITES, SITE_NAME_FIELD, START, END, dash.log)

where `sites` is the same set for every tab: load_sites(), the CSDA sites for optical or thermal validation.

which writes <data repo>/archive_first_look/<tab>.json and rebuilds html/archive_first_look.html from every tab's file
(the data files are published from their own repository: see data_repo.py).
`dash` is a search with no cloud limit, since the SMEs set the limits on the page.

The unit is one acquisition at one site, whatever the catalog calls an item, so vendors can be compared:

- the items of an acquisition at a site (levels, products or Satellogic's 2 km tiles) become one row;
- `cov` is the share of the site's AOI inside the union of those items' footprints;
- `cloud` and the angles are averaged over the items, weighted by their area inside the AOI, so a tiled vendor's cloud
  cover describes the tiles at the site and a whole-scene vendor's describes the scene.
"""

from __future__ import annotations

import json
import sys
import math
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Union

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely
from shapely import affinity
from shapely.ops import unary_union

sys.path.insert(0, str(Path(__file__).parent))
import data_repo  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
DATA_DIR = data_repo.folder("archive_first_look")
PAGE = REPO / "html" / "archive_first_look.html"
TEMPLATE = Path(__file__).with_name("archive_dashboard_template.html")
LAND = Path(__file__).with_name("archive_dashboard_land.txt")
INDEX = "index.json"   # the tab summaries, in DATA_DIR
# Within a vendor, these constellations come first, in this order; the rest follow by name
ORDER = {c: i for i, c in enumerate(["Legion", "WorldView", "GeoEye-1", "QuickBird", "IKONOS"])}
# Vendors whose catalog access is not in place yet: a tab says so (here and on the density page) until their data arrive.
PENDING_VENDORS = {
    "airbus": dict(vendor="Airbus", constellations=["Pléiades", "Pléiades Neo", "SPOT 6/7"], catalog="Airbus OneAtlas"),
    "earthdaily": dict(vendor="EarthDaily", constellations=["EDC"], catalog="EarthDaily EarthPlatform"),
}


def pending_tabs(have_vendors) -> List[dict]:
    """A placeholder tab for each pending vendor with no data yet."""
    return [dict(key=f"{k}-pending", vendor=v["vendor"], constellation=", ".join(v["constellations"]),
                 constellations=v["constellations"], catalog=v["catalog"], pending=True, palette=vendor_palette(v["vendor"]))
            for k, v in PENDING_VENDORS.items() if v["vendor"] not in set(have_vendors)]

# The sites every tab covers: the evaluation sites database, all but the USGS ARD acquisition tiles (site_rows).
SITES = str(REPO / "sites" / "eval_sites_aoi.geojson")
SITE_NAME_FIELD = "Site Name"


def site_rows(sites: gpd.GeoDataFrame) -> pd.Series:
    """Which rows of the sites file are first-look sites: every evaluation site except the USGS ARD acquisition tiles (containers
    ~150 km across rather than sites). The page's Find box and Source / Surface / Program filters narrow them down."""
    return ~sites["aoi_family"].fillna("").str.contains("ARD acquisition area")


def read_sites(sites_file: Union[str, Path] = None, name_field: str = None) -> gpd.GeoDataFrame:
    """The sites file, with sites that share a name told apart by their outline, e.g. "Baotou (1 km box)" and "Baotou
    (3 km circle)": the first look keeps, searches and shows its sites by name."""
    sites_file, name_field = sites_file or SITES, name_field or SITE_NAME_FIELD
    gdf = gpd.read_file(sites_file)
    names = gdf[name_field]
    dup = names.notna() & names.duplicated(keep=False)
    if dup.any():
        size = gdf.get("aoi_size_km", pd.Series(index=gdf.index, dtype=float))
        shape = gdf.get("aoi_shape", pd.Series(index=gdf.index, dtype=object))
        tag = [" ".join(x for x in [f"{s:g} km" if pd.notna(s) else "", str(h) if pd.notna(h) else ""] if x) for s, h in zip(size, shape)]
        gdf.loc[dup, name_field] = [f"{n} ({t})" if t else n for n, t in zip(names[dup], pd.Series(tag, index=gdf.index)[dup])]
        still = dup & gdf[name_field].duplicated(keep=False)   # the same outline too: numbered
        if still.any():
            gdf.loc[still, name_field] += " #" + (gdf[still].groupby(name_field).cumcount() + 1).astype(str)
    return gdf


def load_sites() -> gpd.GeoDataFrame:
    """The first-look sites (site_rows of SITES), named by SITE_NAME_FIELD (read_sites: shared names told apart)."""
    import multistac
    sites = read_sites()
    return multistac.load_sites(sites[site_rows(sites)], site_name_field=SITE_NAME_FIELD)

# What differs between vendors, for the SMEs. Levels are in processing order.
VENDORS = {
    "hydrosat": dict(
        vendor="Hydrosat", bands="VNIR and thermal",
        acquisition="One scene (<code>hydrosat:scene_id</code>). Its L1B and L2 products count once.",
        footprint="One footprint per scene, the same at every level.",
        cloud="For the whole scene, so a cloudy scene can still be clear over a small site.", cloud_scope="scene",
        levels={"L1B": "Combined thermal and VNIR data", "L2": "Surface temperature and surface reflectance"},
        scope="L1B and L2 by day, and nighttime L1B (thermal only). Night scenes have no cloud cover, so the cloud test does not "
              "apply to them. L1A has no cloud cover and is left out: a scene's L1A shares its <code>hydrosat:scene_id</code>, so "
              "what is shown here holds for its L1A."),
    "kuva": dict(
        vendor="Kuva Space", bands="Hyperspectral",
        acquisition="One capture (<code>raw_product_landing_id</code>). Its L1B, L1C and L2A products count once.",
        footprint="One footprint per capture.",
        cloud="For the whole capture, so a cloudy capture can still be clear over a small site.", cloud_scope="scene",
        levels={"L1B": "Level 1B", "L1C": "Level 1C", "L2A": "Level 2A"},
        scope="Kuva Sense reports cloud cover but no view or sun angles, so those tests are off for this tab."),
    "satellogic": dict(
        vendor="Satellogic", bands="Visual quickview, about 0.78 m",
        acquisition="One capture (<code>satl:outcome_id</code>). The catalog cuts a capture into 2 km tiles, and all its "
                    "tiles at a site count as one acquisition.",
        footprint="Search returns only the tiles touching the site, not the whole capture, so the footprint is the union of "
                  "those tiles. Square tiles overshoot the strip edges, which can slightly overstate site coverage.",
        cloud="For the tiles at the site, weighted by their area there, so it is closer to the site than a whole-scene value.",
        cloud_scope="site",
        levels={"QUICKVIEW_VISUAL": "Archive quickview tiles, for browsing", "L1D_SR": "Surface reflectance, held by CSDA"},
        scope="Archive discovery shows quickview tiles. Which levels (L1C, L1D, L1D_SR) can be ordered for a capture is not "
              "shown by search."),
    "legion": dict(
        vendor="Vantor", bands="Pan about 0.35 m, 8-band MS about 1.4 m", match_seconds=120,
        acquisition="One satellite pass. Vantor's catalog and CSDA give a pass different IDs, so records of the same sensor within "
                    "120 seconds are matched and count once.",
        footprint="One strip per pass in Vantor's catalog. CSDA delivers products cut to the order.",
        cloud="For the whole strip, so a cloudy strip can still be clear over a small site.", cloud_scope="scene",
        levels={"LV2A": "Standard: map-projected, coarse DEM (CSDA)", "LV3D": "Ortho: fine DEM (CSDA)"},
        scope="Vantor's catalog shows everything collected; set Source to In CSDA to see what has been delivered. Vantor's catalog "
              "does not list levels, so levels are shown for CSDA products only."),
    "planet": dict(
        vendor="Planet", bands="", cloud_scope="scene", levels={}, csda_checked=False,
        acquisition="One strip (<code>pl:strip_id</code>): a pass is delivered as a run of short scenes, and the scenes of one strip "
                    "at a site count as one acquisition.",
        footprint="The union of the strip's scenes that touch the site.",
        cloud="For each scene, averaged over the scenes at the site by their area there; each scene's value covers the whole scene.",
        scope="Planet's own catalog. CSDA also holds PlanetScope data (CSDA STAC <code>planet</code> collection), which this tab "
              "does not check yet, so In CSDA is not shown.",
        by_constellation={
            "SuperDove": dict(bands="PlanetScope SuperDove: 8-band multispectral, about 3 m",
                              scope="Planet's own catalog, SuperDove only (instrument <code>PSB.SD</code>); earlier Dove generations are "
                                    "left out. CSDA also holds PlanetScope data (CSDA STAC <code>planet</code> collection), not checked "
                                    "here yet. This tab is large, so it loads when opened."),
            "Pelican": dict(bands="Pelican: 6-band multispectral and pan, about 0.5 m",
                            scope="Planet's own catalog (<code>PelicanScene</code>), since May 2025. In CSDA is not shown."),
            "Tanager": dict(bands="Tanager: hyperspectral, about 30 m")}),
    "worldview": dict(
        vendor="Vantor", bands="WorldView-2 and WorldView-3, since 2020",
        acquisition="One catalog strip (Vantor catalog ID).",
        footprint="One strip per acquisition in Vantor's catalog.",
        cloud="For the whole strip, so a cloudy strip can still be clear over a small site.", cloud_scope="scene",
        levels={}, csda_checked=False,
        scope="Vantor's own catalog (<code>wv02</code>, <code>wv03-vnir</code>): what has been collected. CSDA holds WorldView data in "
              "Earthdata CMR, which this tab does not check yet, so In CSDA is not shown. Added year by year, newest first."),
    "vantor_heritage": dict(
        vendor="Vantor", bands="",
        acquisition="One catalog strip (Vantor catalog ID).",
        footprint="One strip per acquisition in Vantor's catalog.",
        cloud="For the whole strip, so a cloudy strip can still be clear over a small site.", cloud_scope="scene",
        levels={}, csda_checked=False,
        scope="Vantor's own catalog: what has been collected. This tab does not check what CSDA holds, so In CSDA is not shown.",
        by_constellation={
            "GeoEye-1": dict(bands="GeoEye-1: pan about 0.41 m, 4-band MS about 1.65 m, since 2008",
                             scope="Vantor's own catalog (<code>ge01</code>): what has been collected. This tab does not check what "
                                   "CSDA holds, so In CSDA is not shown."),
            "QuickBird": dict(bands="QuickBird: pan about 0.61 m, 4-band MS about 2.4 m, 2001 to 2015",
                              scope="Vantor's own catalog (<code>qb02</code>): what was collected. This tab does not check what "
                                    "CSDA holds, so In CSDA is not shown."),
            "IKONOS": dict(bands="IKONOS: pan about 0.82 m, 4-band MS about 3.2 m, 2000 to 2015",
                           scope="Vantor's own catalog (<code>ik02</code>): what was collected. This tab does not check what "
                                 "CSDA holds, so In CSDA is not shown.")}),
    # Ready for when catalog access starts (stac_providers.yaml: airbus, earthdaily); check these descriptions against real items then
    "airbus": dict(
        vendor="Airbus", bands="", csda_checked=False,
        acquisition="One acquisition (<code>acquisition_identifier</code>, e.g. ACQ_PNEO4_...).",
        footprint="One footprint per acquisition in Airbus's catalog.",
        cloud="For the whole acquisition, so a cloudy one can still be clear over a small site.", cloud_scope="scene",
        levels={"ALBUM": "Archive catalog record (orderable as ortho, projected or sensor products)"},
        scope="Airbus's own catalog (OneAtlas STAC API): what has been collected. Off-nadir is the incidence angle at the ground, a "
              "little larger than the satellite's off-nadir angle. CSDA's own Airbus holdings are tracked on the Airbus augmentation "
              "page, so In CSDA is not shown here.",
        by_constellation={
            "Pleiades": dict(bands="Pleiades 1A/1B: pan 0.5 m, 4-band MS 2 m"),
            "Pleiades Neo": dict(bands="Pleiades Neo 3/4: pan 0.3 m, 6-band MS 1.2 m"),
            "SPOT": dict(bands="SPOT 6/7: pan 1.5 m, 4-band MS 6 m")}),
    "earthdaily": dict(
        vendor="EarthDaily", bands="EarthDaily constellation: multispectral, VNIR to thermal",
        acquisition="One scene.",
        footprint="One footprint per scene.",
        cloud="For the whole scene, so a cloudy scene can still be clear over a small site.", cloud_scope="scene",
        levels={}, csda_checked=False,
        scope="EarthDaily's own catalog (EarthPlatform STAC)."),
}


def _flat(geometry, lat: float):
    """Longitudes scaled to their length at this latitude, so areas compare without a projection."""
    return affinity.scale(geometry, xfact=math.cos(math.radians(lat)), yfact=1, origin=(0, 0))


def _number(value, digits: int = 1) -> Optional[float]:
    return None if value is None or pd.isna(value) else round(float(value), digits)


def _weighted(rows: pd.DataFrame, column: str, weights: pd.Series) -> Optional[float]:
    if column not in rows:
        return None
    values = pd.to_numeric(rows[column], errors="coerce")
    known = values.notna() & (weights > 0)
    if known.any():
        return float((values[known] * weights[known]).sum() / weights[known].sum())
    return float(values.mean()) if values.notna().any() else None


def merge_passes(gdf: gpd.GeoDataFrame, seconds: float) -> gpd.GeoDataFrame:
    """One acquisition_id per pass when catalogs name it differently: records of a sensor this close in time, CSDA's id first."""
    times = pd.to_datetime(gdf["datetime"].map(pd.Timestamp), utc=True)
    order = gdf.assign(_t=times).sort_values(["sensor", "_t"])
    gap = order.groupby("sensor")._t.diff().dt.total_seconds()
    order["_pass"] = (gap.isna() | (gap > seconds)).cumsum()
    first = order.sort_values(["_pass", "provider"]).groupby("_pass").acquisition_id.first()   # 'csda' sorts first
    return gdf.assign(acquisition_id=order._pass.map(first).reindex(gdf.index))


def _time_of_day(rows: pd.DataFrame) -> Optional[str]:
    """As the catalog says, or from the sun where it does not."""
    if "hydrosat:day_night" in rows and rows["hydrosat:day_night"].notna().any():
        return str(rows["hydrosat:day_night"].dropna().iloc[0]).lower()
    sun = pd.to_numeric(rows.get("sun_elevation"), errors="coerce") if "sun_elevation" in rows else None
    return None if sun is None or sun.isna().all() else ("day" if sun.mean() > 0 else "night")


def _rings(geometry, tolerance: float) -> List[List[List[float]]]:
    """Outer rings of a polygon or multipolygon as [[lon, lat], ...] lists, simplified, for the page's maps."""
    if geometry is None or geometry.is_empty:
        return []
    geometry = geometry.simplify(tolerance, preserve_topology=True)
    polygons = list(geometry.geoms) if geometry.geom_type in ("MultiPolygon", "GeometryCollection") else [geometry]
    return [[[round(x, 4), round(y, 4)] for x, y in p.exterior.coords] for p in polygons if p.geom_type == "Polygon"]


def acquisitions(gdf: gpd.GeoDataFrame, sites: gpd.GeoDataFrame, levels: List[str], sensors: List[str],
                 site_names: List[str]):
    """One record per acquisition and site, and each record's whole footprint (not clipped to the site). Done for all
    acquisitions at once: shapely's array functions per catalog row, then sums per acquisition, so the only Python loops are
    a union per acquisition (Planet: ~3.5 M rows in ~0.5 M acquisitions, minutes rather than hours).
    Per acquisition: cloud, off-nadir, sun and satellite angles are the means of its rows weighted by each row's area over
    the site (the plain mean where no row with a value covers the site); cov is the share of the site its rows cover."""
    aoi = {}
    for name, geometry in zip(sites.site_name, sites.geometry):
        lat = geometry.centroid.y
        aoi[name] = (_flat(geometry.buffer(0), lat), lat)
    rows = gdf[gdf.site_name.isin(list(aoi)) & gdf.acquisition_id.notna()]
    rows = rows.assign(_t=pd.to_datetime(rows["datetime"].map(pd.Timestamp), utc=True))
    rows = rows.sort_values(["site_name", "acquisition_id"], kind="stable")   # by site, then acquisition; rows keep their order
    n = len(rows)
    if not n:
        return [], []
    site_key, acq_key = rows.site_name.to_numpy(), rows.acquisition_id.to_numpy()
    first = np.ones(n, bool)
    first[1:] = (site_key[1:] != site_key[:-1]) | (acq_key[1:] != acq_key[:-1])
    start = np.flatnonzero(first)
    end = np.append(start[1:], n)
    group, m = np.cumsum(first) - 1, len(start)

    # per row: the footprint made valid, flattened at its site's latitude (as _flat), and its part over the site
    geoms = np.asarray(rows.geometry.values, dtype=object)
    lat = rows.site_name.map({k: v[1] for k, v in aoi.items()}).to_numpy(float)
    shape = np.asarray(rows.site_name.map({k: v[0] for k, v in aoi.items()}).to_numpy(), dtype=object)
    whole = shapely.buffer(geoms, 0)
    coords, index = shapely.get_coordinates(whole, return_index=True)
    coords[:, 0] *= np.cos(np.radians(lat))[index]
    part = shapely.intersection(shapely.set_coordinates(whole.copy(), coords), shape)
    weight = np.nan_to_num(shapely.area(part))

    def column(name):
        return pd.to_numeric(rows[name], errors="coerce").to_numpy(float) if name in rows else None

    def per(values):   # sum per acquisition
        return np.bincount(group, values, m)

    def weighted(name):
        v = column(name)
        if v is None:
            return [None] * m
        has = ~np.isnan(v)
        known = has & (weight > 0)
        num, den = per(np.where(known, v * weight, 0)), per(np.where(known, weight, 0))
        mean = per(np.where(has, v, 0)) / np.maximum(per(has), 1)
        out = np.where(per(known) > 0, num / np.where(den > 0, den, 1), np.where(per(has) > 0, mean, np.nan))
        return [None if x != x else round(float(x), 1) for x in out]

    # per acquisition: the union of its parts over the site (coverage) and of its whole footprints (the map)
    covered = [shapely.area(shapely.union_all(part[i:j])) for i, j in zip(start, end)]
    site_area = {k: v[0].area for k, v in aoi.items()}
    cov = [round(float(100 * min(c / site_area[site_key[i]], 1.0)), 0) if site_area[site_key[i]] else None
           for c, i in zip(covered, start)]
    footprints = [_rings(shapely.union_all(whole[i:j]), 0.001) for i, j in zip(start, end)]

    held = rows.provider.eq("csda").to_numpy()
    if "in_csda" in rows:
        held = held | rows.in_csda.fillna(False).astype(bool).to_numpy()
    items = pd.Series(rows.id.to_numpy()).groupby(group).nunique().reindex(range(m), fill_value=0).to_numpy()
    level_of = {v: k for k, v in enumerate(levels)}
    bits = np.bitwise_or.reduceat(np.array([1 << level_of[v] if v in level_of else 0 for v in rows.processing_level], dtype=np.int64), start)
    t_ns = rows._t.dt.tz_convert("UTC").dt.tz_localize(None).to_numpy().astype("datetime64[ns]").astype(np.int64)
    days = pd.to_datetime(np.minimum.reduceat(t_ns, start)).strftime("%Y-%m-%d")
    # day or night (as _time_of_day): what the catalog says, its first value in the acquisition, or from the mean sun elevation
    sun = column("sun_elevation")
    sun_mean = (np.where(per(~np.isnan(sun)) > 0, per(np.nan_to_num(sun)) / np.maximum(per(~np.isnan(sun)), 1), np.nan)
                if sun is not None else np.full(m, np.nan))
    said = [None] * m
    if "hydrosat:day_night" in rows:
        for g, v in zip(group, rows["hydrosat:day_night"]):
            if said[g] is None and not pd.isna(v):
                said[g] = str(v).lower()
    dn = [said[g] if said[g] is not None else (None if sun_mean[g] != sun_mean[g] else "day" if sun_mean[g] > 0 else "night")
          for g in range(m)]

    site_of, sensor_of = {v: k for k, v in enumerate(site_names)}, {v: k for k, v in enumerate(sensors)}
    columns = dict(s=[site_of[site_key[i]] for i in start], n=[sensor_of[v] for v in rows.sensor.to_numpy()[start]],
                   a=[str(acq_key[i]) for i in start], d=list(days), cloud=weighted("cloud_cover"), off=weighted("off_nadir"),
                   cov=cov, sun=weighted("sun_elevation"), sunaz=weighted("sun_azimuth"), az=weighted("sat_azimuth"),
                   el=weighted("sat_elevation"), items=[int(x) for x in items],
                   lv=[[k for k in range(len(levels)) if b >> k & 1] for b in bits], csda=[bool(x) for x in per(held) > 0], dn=dn)
    keys = list(columns)
    return [dict(zip(keys, values)) for values in zip(*(columns[k] for k in keys))], footprints


def _site_table(sites: gpd.GeoDataFrame, sites_file: Union[str, Path], name_field: str) -> List[dict]:
    """Each site's place and its own requirements from the sites file, where it has them."""
    limits = read_sites(sites_file, name_field).drop_duplicates(name_field).set_index(name_field)
    out = []
    for name, geometry in zip(sites.site_name, sites.geometry):
        row = limits.loc[name] if name in limits.index else {}
        point = geometry.representative_point()
        out.append({"name": name, "lon": round(point.x, 3), "lat": round(point.y, 3),
                    "cloud": _number(row.get("max_cloud_pct_aoi")), "scene": _number(row.get("max_cloud_pct_scene")),
                    "off": _number(row.get("max_view_angle")),
                    "need": _number(row.get("min_num_acqs"), 0), "ideal": _number(row.get("ideal_num_acqs"), 0),
                    **_site_fields(row)})
    return sorted(out, key=lambda s: s["name"].lower())


SITE_FIELDS = {"source": "Source", "domain": "Surface Domain", "program": "Program Use",   # the page's site filters
               "location": "Location Name", "country": "Country", "abbrev": "Site Name abbrev"}   # ...and what Find searches


def _site_fields(row) -> dict:
    get = row.get if hasattr(row, "get") else (lambda k: None)
    return {k: (None if pd.isna(get(col)) else str(get(col)).strip()) if get(col) is not None else None for k, col in SITE_FIELDS.items()}


def add_site_fields(data_dir: Path = DATA_DIR, sites_file: Union[str, Path] = None, name_field: str = None) -> None:
    """Add Source, Surface Domain and Program Use to the sites of tabs already published (no catalog search)."""
    sites_file, name_field = sites_file or SITES, name_field or SITE_NAME_FIELD
    table = read_sites(sites_file, name_field).drop_duplicates(name_field).set_index(name_field)
    for path in sorted(Path(data_dir).glob("*.json")):
        if path.name == INDEX or path.name.endswith(".ids.json"):
            continue
        tab = json.loads(path.read_text(encoding="utf-8"))
        for site in tab.get("sites", []):
            site.update(_site_fields(table.loc[site["name"]] if site["name"] in table.index else {}))
        path.write_text(json.dumps(tab, separators=(",", ":")), encoding="utf-8")


def tab_data(vendor: str, gdf: gpd.GeoDataFrame, sites: gpd.GeoDataFrame, sites_file: Union[str, Path], name_field: str,
             start: str, end: str, log: pd.DataFrame, constellation: str) -> dict:
    info = {**VENDORS[vendor], **VENDORS[vendor].get("by_constellation", {}).get(constellation, {})}
    gdf = gdf[gdf.constellation.eq(constellation)]
    if info.get("match_seconds"):
        gdf = merge_passes(gdf, info["match_seconds"])
    known = [k for k in info["levels"] if k in set(gdf.processing_level)]
    levels = known + sorted(set(gdf.processing_level.dropna()) - set(known))
    sensors = sorted(gdf.sensor.dropna().unique())
    site_rows = _site_table(sites, sites_file, name_field)
    records, footprints = acquisitions(gdf, sites, levels, sensors, [s["name"] for s in site_rows])
    outline = dict(zip(sites.site_name, sites.geometry))
    fp = {"sites": [_rings(outline[s["name"]].buffer(0), 0.0002) for s in site_rows], "acqs": footprints}
    failed = sorted(log.loc[log["status"] == "failed", "site_name"].dropna().unique())
    return {"key": f"{vendor}-{constellation}".lower().replace(" ", "-"), "vendor": info["vendor"], "constellation": constellation,
            "bands": info["bands"], "acquisition": info["acquisition"], "footprint": info["footprint"], "cloud": info["cloud"],
            "cloud_scope": info["cloud_scope"], "csda_checked": info.get("csda_checked", True),
            "scope": info["scope"], "searched": f"{pd.Timestamp.today():%-d %b %Y}", "start": start, "end": end,
            "failed": failed, "items": int(gdf.id.nunique()),
            "levels": [{"code": k, "plain": info["levels"].get(k, "")} for k in levels],
            "sensors": sensors, "sites": site_rows, "acqs": records}, fp


def build(page: Path = PAGE, data_base: str = data_repo.DATA_URL + "archive_first_look/") -> Path:
    """The tab summaries (<data repo>/archive_first_look/index.json, from every tab's data file) and the page, which reads
    them from `data_base`. The page itself only changes with the template, so a daily refresh touches the data repo only."""
    convert_tabs(DATA_DIR)   # any tab still published as JSON records becomes column files first
    tabs = sorted((json.loads(p.read_text(encoding="utf-8")) for p in DATA_DIR.glob("*.json")
                   if p.name != INDEX and not p.name.endswith(".ids.json")),
                  key=lambda t: (t["vendor"], ORDER.get(t["constellation"], len(ORDER)), t["constellation"]))   # a vendor's side by side
    for t in tabs:
        t["palette"] = vendor_palette(t["vendor"])
        t.pop("acqs", None)   # the page reads a tab's acquisitions from its column files when the tab is opened
    tabs += pending_tabs(t["vendor"] for t in tabs)   # after the vendors with data, so the page opens on one of them
    (DATA_DIR / INDEX).write_text(json.dumps({"tabs": tabs, "land": LAND.read_text(encoding="utf-8").strip(),
                                              "updated": f"{pd.Timestamp.today():%-d %b %Y}"}, separators=(",", ":")), encoding="utf-8")
    html = TEMPLATE.read_text(encoding="utf-8").replace("/*DATA*/null", json.dumps({"index": True, "data_base": data_base}))
    page.write_text(html, encoding="utf-8")
    return page


def write_footprints(tab: dict, fp: dict, folder: Path) -> None:
    """One file per site (<folder>/<site index>.json): opening a site loads only its footprints."""
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob("*.json"):
        old.unlink()
    by_site: Dict[int, dict] = {}
    for i, (record, rings) in enumerate(zip(tab["acqs"], fp["acqs"])):
        by_site.setdefault(record["s"], {})[i] = rings
    for s, acqs in by_site.items():
        (folder / f"{s}.json").write_text(json.dumps({"site": fp["sites"][s], "acqs": acqs}, separators=(",", ":")), encoding="utf-8")


# A tab's acquisitions are stored column by column in <key>.bin (about 23 bytes each, against about 165 as JSON records), with
# the acquisition IDs in <key>.ids.json and the tab's description in <key>.json; the page decodes them when the tab is opened.
# Columns, in file order (4-byte, then 2-byte, then 1-byte values, so each starts aligned): name, type, how stored.
#   u   uint32  index into <key>.ids.json (the acquisition ID)
#   s   uint16  site index            d   uint16  days since 2000-01-01
#   cloud, off, cov, sun_az, az, el   uint16  value x 10 (65535 = not reported); sun  uint16  (value + 90) x 10
#   items uint16                      n   uint16  sensor index (one per satellite: SuperDove has over 300)
#   flags uint8   1 night, 2 day, 4 in CSDA     lv  uint8  bit k = level k
NONE16 = 65535
DAY0 = pd.Timestamp("2000-01-01")
COLUMNS = [("u", "<u4"), ("s", "<u2"), ("d", "<u2"), ("cloud", "<u2"), ("off", "<u2"), ("cov", "<u2"), ("items", "<u2"),
           ("sun", "<u2"), ("sun_az", "<u2"), ("az", "<u2"), ("el", "<u2"), ("n", "<u2"), ("flags", "u1"), ("lv", "u1")]
_SOURCE = {"cloud": "cloud", "off": "off", "cov": "cov", "sun": "sun", "sun_az": "sunaz", "az": "az", "el": "el"}


def tab_columns(acqs: List[dict]) -> tuple:
    """(columns as numpy arrays, the acquisition IDs) for a tab's acquisition records."""
    ids, index = [], {}
    cols = {name: np.zeros(len(acqs), dtype=dt) for name, dt in COLUMNS}
    for i, a in enumerate(acqs):
        if a["a"] not in index:
            index[a["a"]] = len(ids); ids.append(a["a"])
        cols["u"][i] = index[a["a"]]
        cols["s"][i], cols["n"][i] = a["s"], a["n"]
        cols["d"][i] = (pd.Timestamp(a["d"]) - DAY0).days
        for name, key in _SOURCE.items():
            v = a.get(key)
            cols[name][i] = NONE16 if v is None else int(round((v + (90 if name == "sun" else 0)) * 10))
        cols["items"][i] = min(int(a.get("items") or 0), NONE16)
        cols["flags"][i] = (1 if a.get("dn") == "night" else 2 if a.get("dn") == "day" else 0) | (4 if a.get("csda") else 0)
        cols["lv"][i] = sum(1 << k for k in a.get("lv") or [])
    return cols, ids


def write_tab_files(tab: dict, data_dir: Path) -> None:
    """<key>.json (the tab without its acquisitions), <key>.bin (the acquisitions, column by column) and <key>.ids.json."""
    acqs = tab["acqs"]
    if len(tab["sensors"]) >= NONE16 or len(tab["levels"]) > 8 or len(tab["sites"]) >= NONE16:
        raise ValueError(f"{tab['key']}: too many sensors, levels or sites for the binary columns")
    cols, ids = tab_columns(acqs)
    layout, offset = [], 0
    for name, dt in COLUMNS:
        layout.append({"name": name, "type": dt, "offset": offset}); offset += cols[name].nbytes
    meta = {k: v for k, v in tab.items() if k != "acqs"}
    meta.update(rows=len(acqs), ids=len(ids), columns=layout)
    data_dir = Path(data_dir)
    (data_dir / f"{tab['key']}.bin").write_bytes(b"".join(cols[name].tobytes() for name, _ in COLUMNS))
    (data_dir / f"{tab['key']}.ids.json").write_text(json.dumps(ids, separators=(",", ":")), encoding="utf-8")
    (data_dir / f"{tab['key']}.json").write_text(json.dumps(meta, separators=(",", ":")), encoding="utf-8")


def convert_tabs(data_dir: Path = DATA_DIR) -> None:
    """Rewrite tabs published as JSON records into the column files (no catalog search), checking that every value decodes back."""
    for path in sorted(Path(data_dir).glob("*.json")):
        if path.name == INDEX or path.name.endswith(".ids.json"):
            continue
        tab = json.loads(path.read_text(encoding="utf-8"))
        if "acqs" not in tab:
            continue
        cols, ids = tab_columns(tab["acqs"])
        for i, a in enumerate(tab["acqs"]):   # every value must come back as it was
            assert ids[cols["u"][i]] == a["a"] and cols["s"][i] == a["s"] and cols["n"][i] == a["n"]
            assert (DAY0 + pd.Timedelta(days=int(cols["d"][i]))).strftime("%Y-%m-%d") == a["d"]
            for name, key in _SOURCE.items():
                raw = cols[name][i]; v = None if raw == NONE16 else raw / 10 - (90 if name == "sun" else 0)
                assert (v is None and a.get(key) is None) or (a.get(key) is not None and abs(v - a[key]) < 1e-6), (path.name, i, key, v, a.get(key))
        write_tab_files(tab, data_dir)
        print(f"{tab['key']}: {len(tab['acqs']):,} acquisitions, {len(ids):,} IDs, "
              f"{(Path(data_dir) / (tab['key'] + '.bin')).stat().st_size / 1e6:.1f} MB columns")


def publish(vendor: str, gdf: gpd.GeoDataFrame, sites: gpd.GeoDataFrame, sites_file: Union[str, Path], name_field: str,
            start: str, end: str, log: pd.DataFrame, data_dir: Path = DATA_DIR, page: Path = PAGE, rebuild: bool = True) -> Path:
    """Writes this vendor's tabs, one per constellation, and (rebuild) the summaries and the page. Vendors refreshed side by
    side pass rebuild=False and the summaries are rebuilt once after them all."""
    Path(data_dir).mkdir(parents=True, exist_ok=True)
    for constellation in sorted(gdf.constellation.dropna().unique()):
        tab, fp = tab_data(vendor, gdf, sites, sites_file, name_field, start, end, log, constellation)
        write_footprints(tab, fp, Path(data_dir) / "fp" / tab["key"])
        write_tab_files(tab, data_dir)
        print(f"{tab['vendor']} {constellation}: {len(tab['acqs'])} acquisition-site rows, {tab['items']} catalog items, "
              f"{len(tab['sites'])} sites")
    if not rebuild:
        return Path(data_dir)
    built = build(page)
    print(built)
    return built


# Vendor colors, shared with the Vendor Specs page (vendor_specs.AFFILIATION_COLORS). The exact color marks the vendor;
# data marks use a light-to-dark ramp of its hue, so light colors such as Vantor's cyan still contrast with the page.
AFFILIATION = {"Hydrosat": "HydroSat", "Kuva Space": "Kuva", "Satellogic": "Satellogic", "Vantor": "Vantor", "Planet": "Planet Labs",
               "Airbus": "Airbus", "EarthDaily": "EarthDaily", "USGS / NASA": "US Agency", "ESA": "ESA"}
RAMP_L = {"light": [0.90, 0.82, 0.73, 0.64, 0.55, 0.46, 0.37], "dark": [0.40, 0.48, 0.56, 0.65, 0.74, 0.83, 0.91],
          # maps: the lightest step is one acquisition, so it starts darker and must stand out from the page
          "map_light": [0.73, 0.65, 0.57, 0.49, 0.41, 0.33], "map_dark": [0.52, 0.60, 0.68, 0.76, 0.84, 0.92]}


def _to_oklch(hex_color: str):
    r, g, b = [int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in (r, g, b)]
    l_ = (0.4122214708 * lin[0] + 0.5363325363 * lin[1] + 0.0514459929 * lin[2]) ** (1 / 3)
    m_ = (0.2119034982 * lin[0] + 0.6806995451 * lin[1] + 0.1073969566 * lin[2]) ** (1 / 3)
    s_ = (0.0883024619 * lin[0] + 0.2817188376 * lin[1] + 0.6299787005 * lin[2]) ** (1 / 3)
    L = 0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_
    a = 1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_
    bb = 0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_
    return L, math.hypot(a, bb), math.atan2(bb, a)


def _from_oklch(L: float, C: float, h: float):
    a, b = C * math.cos(h), C * math.sin(h)
    l_, m_, s_ = L + 0.3963377774 * a + 0.2158037573 * b, L - 0.1055613458 * a - 0.0638541728 * b, L - 0.0894841775 * a - 1.2914855480 * b
    l, m, s = l_ ** 3, m_ ** 3, s_ ** 3
    lin = (4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s, -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
           -0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s)
    if min(lin) < -1e-4 or max(lin) > 1 + 1e-4:
        return None
    rgb = [12.92 * c if c <= 0.0031308 else 1.055 * max(c, 0) ** (1 / 2.4) - 0.055 for c in lin]
    return "#" + "".join(f"{round(min(max(c, 0), 1) * 255):02x}" for c in rgb)


# A vendor's name as a rounded tag in its affiliation color (pages with light and dark modes pick --tl/--il or --td/--id).
# Pages add TAG_CSS once; `surface` is the page background the tag's color is mixed with.
TAG_CSS = (".vtag{{display:inline-block;white-space:nowrap;padding:1px 10px;border-radius:9999px;font-weight:650;"
           "background:color-mix(in oklab,var(--tl) 65%,{surface});color:var(--il)}}")
TAG_CSS_DARK = ".vtag{{background:color-mix(in oklab,var(--td) 65%,{surface});color:var(--id)}}"


def tag_colors(vendor: str) -> dict:
    """The tag's colors: the lightest and darkest steps of the vendor's ramp, for light and dark pages."""
    p = vendor_palette(vendor)
    return {"light": [p["light"][0], p["light"][6]], "dark": [p["dark"][0], p["dark"][6]]}


def tag_html(vendor: str, text: Optional[str] = None) -> str:
    import html as _html
    c = tag_colors(vendor)
    return (f'<span class="vtag" style="--tl:{c["light"][0]};--il:{c["light"][1]};--td:{c["dark"][0]};--id:{c["dark"][1]}">'
            f'{_html.escape(text or vendor)}</span>')


def vendor_palette(vendor: str) -> dict:
    """The vendor's color and its ramps for light and dark pages: its hue, with the chroma lowered where it leaves sRGB."""
    from vendor_specs import AFFILIATION_COLORS
    color = AFFILIATION_COLORS.get(AFFILIATION.get(vendor, vendor), "#2a78d6")
    _, chroma, hue = _to_oklch(color)
    ramp = {}
    for mode, steps in RAMP_L.items():
        out = []
        for L in steps:
            C = max(chroma, 0.09)
            while _from_oklch(L, C, hue) is None and C > 0:
                C -= 0.005
            out.append(_from_oklch(L, C, hue))
        ramp[mode] = out
    return {"color": color, **ramp}
