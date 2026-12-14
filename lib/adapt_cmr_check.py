"""What CSDA's holdings in NASA's Earthdata catalog (CMR) are missing, against the record of very-high-resolution (VHR)
imagery once held on ADAPT.

The record is the NGA footprint archive geodatabase (one outline per image file that has left ADAPT, kept by NCCS, with the
reason it left). CMR is NASA's catalog of CSDA's
Maxar (Vantor) archive. Both name each image the same way, e.g.

    WV03_20240531185155_10400100953CC400_24MAY31185155-P1BS-508988098030_01_P001
    satellite, date and time, catalog ID (the strip), product (P1BS pan / M1BS multispectral), order and part

so an image is "in CMR" when CMR holds a granule of exactly that name, and "missing" otherwise. Images are also checked by
catalog ID, because a strip may be in CMR under another order of the same collection.

Steps (notebooks/adapt_cmr_check.ipynb):
    harvest_cmr()       every Maxar granule name in CMR, one file per collection and year (about an hour; run on a forest node)
    read_footprint()    the ADAPT record, slimmed to what the check needs, saved as parquet
    cross_check()       one row per ADAPT image: in CMR or missing, and whether its strip is in CMR at all
    summary tables and plots for sharing; missing_list() for re-requesting

    python lib/adapt_cmr_check.py harvest      # CMR names, resumable
"""
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Iterable, List, Optional

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import multistac  # noqa: E402

WORK = Path("/explore/nobackup/people/pmontesa/adapt_cmr_check")
FOOTPRINT = WORK / "nga_footprint_20260417.gdb"
CMR_DIR = WORK / "cmr_names"
YEARS = range(1999, pd.Timestamp.today().year + 1)

# CSDA's Maxar collections in CMR, including those that are listed but hold nothing (QuickBird, IKONOS, ...)
SATELLITES = {"WV01": "WorldView-1", "WV02": "WorldView-2", "WV03": "WorldView-3", "WV04": "WorldView-4",
              "GE01": "GeoEye-1", "QB02": "QuickBird", "IK01": "IKONOS", "IKONOS": "IKONOS", "OV03": "OrbView-3"}
# The product code's first letter is the kind of image, the rest its processing level (1BS basic, 2AS/4AS map-ready, ...)
PRODUCTS = {"P": "Panchromatic", "M": "Multispectral", "S": "Pan-sharpened", "A": "SWIR", "C": "CAVIS"}

# Catalog IDs are 16 hex characters, except WorldView-4's (a long code ending in -inv); Level 2A images add a tile (_R2C1)
NAME = re.compile(r"^(?P<sat>[A-Z0-9]+)_(?P<when>\d{14})_(?P<catalog_id>[0-9A-F]{16}|[0-9a-f-]{36}(?:-inv)?)_\d{2}[A-Z]{3}\d{8}-"
                  r"(?P<prod_code>[A-Z0-9]{4})(?:_(?P<tile>R\d+C\d+))?-(?P<order>\d+_\d+)_(?P<part>P\d+)$")


def maxar_collections() -> List[str]:
    """CSDA's Maxar collections in CMR (all but PlanetScope), with their image counts."""
    cols = multistac.get_provider("csda-cmr").list_collections()
    return sorted(c for c in cols.id if not c.startswith("PS"))


def parse_names(names: Iterable[str]) -> pd.DataFrame:
    """Image names -> satellite, time, catalog ID, product code, order and part. Names that do not fit stay, unparsed."""
    s = pd.Series(list(names), dtype=object, name="scene_id")
    parts = s.str.extract(NAME)
    parts["time"] = pd.to_datetime(parts.pop("when"), format="%Y%m%d%H%M%S", errors="coerce")
    return pd.concat([s, parts], axis=1)


# ------------------------------------------------------------------------------------------------------------------ CMR

def _harvest_one(job) -> str:
    collection, year = job
    path = CMR_DIR / collection / f"{year}.parquet"
    if path.exists():
        return f"{collection} {year}: kept"
    started = time.time()
    for attempt in range(5):   # a dropped connection (even a lost DNS lookup) costs this collection-year a retry, not the run
        try:
            names = multistac.get_provider("csda-cmr").granule_names(collection, f"{year}-01-01T00:00:00Z", f"{year}-12-31T23:59:59Z")
            break
        except RuntimeError as error:
            if attempt == 4:
                return f"{collection} {year}: FAILED ({str(error)[:120]}); run again to retry"
            time.sleep(60 * (attempt + 1))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    pd.DataFrame({"scene_id": names}).to_parquet(tmp)
    tmp.rename(path)
    return f"{collection} {year}: {len(names):,} images, {time.time() - started:.0f} s"


def harvest_cmr(collections: Optional[List[str]] = None, years: Iterable[int] = YEARS, workers: int = 4) -> None:
    """Every granule name in CSDA's Maxar collections, one parquet file per collection and year under CMR_DIR.
    Resumable: finished files are kept. The newest year is always fetched again, as CMR may still be adding to it."""
    collections = collections or maxar_collections()
    this_year = pd.Timestamp.today().year
    for c in collections:
        stale = CMR_DIR / c / f"{this_year}.parquet"
        if stale.exists():
            stale.unlink()
    jobs = [(c, y) for c in collections for y in years]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for line in pool.map(_harvest_one, jobs):
            if not line.endswith("kept") and not line.endswith(": 0 images, 0 s"):
                print(line, flush=True)
    print("CMR harvest done", flush=True)


CMR_TABLE = WORK / "cmr_holdings.parquet"


def cmr_holdings(rebuild: bool = False) -> pd.DataFrame:
    """Every CMR image name harvested, parsed, with its collection and processing level (L1B, L2A).
    Cached as CMR_TABLE; rebuild after a new harvest."""
    if CMR_TABLE.exists() and not rebuild:
        return pd.read_parquet(CMR_TABLE)
    frames = [pd.read_parquet(p).assign(collection=p.parent.name) for p in sorted(CMR_DIR.glob("*/*.parquet"))]
    names = pd.concat(frames, ignore_index=True)
    table = parse_names(names.scene_id).assign(collection=names.collection.values)
    table["level"] = table.collection.str.extract(r"_(L1B|L2A|3D)$", expand=False)
    for c in ("sat", "prod_code", "collection", "level"):
        table[c] = table[c].astype("category")
    table.to_parquet(CMR_TABLE)
    return table


# ------------------------------------------------------------------------------------------------------------ ADAPT record

FP_TABLE = WORK / "footprint.parquet"

# How each image left ADAPT, from the footprint's archive_reason, in plain words. An image listed more than once keeps
# the first of these that applies: a copy sent on says more about its fate than a deleted duplicate.
REMOVAL = {"Moved to AWS - deleted": "Moved to AWS",
           "STAGED AMES": "Staged for NASA Ames",
           "SENT AMES": "Sent to NASA Ames",
           "mfp eval loser - deleted": "Deleted as a duplicate",
           "Ingest duplicate - deleted": "Deleted as a duplicate",
           "file already exists in the master footprint": "Deleted as a duplicate",
           "file not found": "File not found"}
REMOVAL_ORDER = list(dict.fromkeys(REMOVAL.values())) + ["Not recorded"]


def removal_path(reason: pd.Series) -> pd.Categorical:
    """archive_reason -> REMOVAL. The NASA Ames transfers are logged by batch ('SENT AMES WV01_2007_...'), so by prefix."""
    r = reason.astype(object).fillna("").astype(str)
    key = r.str.extract(r"^((?:SENT|STAGED) AMES)", expand=False).fillna(r)
    return pd.Categorical(key.map(REMOVAL).fillna("Not recorded"), categories=REMOVAL_ORDER, ordered=True)
# What the check and its plots use, where the footprint has it (no outlines: the maps use each image's center)
FP_COLUMNS = ["scene_id", "strip_id", "catalog_id", "prod_code", "spec_type", "sensor", "acq_time", "cloudcover", "off_nadir",
              "cent_lat", "cent_long", "country", "status", "file_fmt", "s_filepath", "area_km2", "stereopair", "prod_short",
              "file_sz", "source", "added_date", "archive_reason", "archive_date"]


def footprint_layer(gdb: Path = FOOTPRINT) -> str:
    """The geodatabase's largest layer: the footprint table."""
    import pyogrio
    layers = pyogrio.list_layers(gdb)
    return max(layers[:, 0], key=lambda name: pyogrio.read_info(gdb, layer=name)["features"])


def read_footprint(gdb: Path = FOOTPRINT, rebuild: bool = False) -> pd.DataFrame:
    """The ADAPT record, one row per image, without outlines; cached as FP_TABLE. An image listed more than once (about 1%,
    e.g. a duplicate deleted and its twin sent on) counts once, keeping the row whose removal path comes first in
    REMOVAL_ORDER; `copies` says how many rows it had."""
    if FP_TABLE.exists() and not rebuild:
        return pd.read_parquet(FP_TABLE)
    import pyogrio
    layer = footprint_layer(gdb)
    have = {f.lower(): f for f in pyogrio.read_info(gdb, layer=layer)["fields"]}
    cols = [have[c] for c in FP_COLUMNS if c in have]
    fp = pyogrio.read_dataframe(gdb, layer=layer, columns=cols, read_geometry=False, use_arrow=True)
    fp.columns = [c.lower() for c in fp.columns]
    fp = fp.rename(columns={"status": "adapt_status"})   # the footprint's own note; `status` is the check's result
    fp["removal"] = removal_path(fp.get("archive_reason", pd.Series(index=fp.index, dtype=object)))
    fp["copies"] = fp.groupby("scene_id").scene_id.transform("size")
    fp = fp.sort_values("removal", kind="stable").drop_duplicates("scene_id").sort_index().reset_index(drop=True)
    names = parse_names(fp.scene_id)
    fp["sat"] = names.sat.fillna(fp.get("sensor"))
    fp["catalog_id"] = fp.get("catalog_id", names.catalog_id).fillna(names.catalog_id)
    fp["prod_code"] = fp.get("prod_code", names.prod_code).fillna(names.prod_code)
    fp["time"] = pd.to_datetime(fp.get("acq_time", names.time), utc=True, errors="coerce").dt.tz_localize(None)
    fp["time"] = fp.time.fillna(names.time)
    for c in ("cloudcover", "off_nadir", "cent_lat", "cent_long", "area_km2", "file_sz"):
        if c in fp:
            fp[c] = pd.to_numeric(fp[c], errors="coerce")
    if "cloudcover" in fp:
        fp.loc[fp.cloudcover < 0, "cloudcover"] = np.nan   # -999: not recorded
    if "cloudcover" in fp and fp.cloudcover.max() <= 1:   # stored as a fraction: percent, like CMR's pages
        fp["cloudcover"] = fp.cloudcover * 100
    for c in ("sat", "prod_code", "spec_type", "sensor", "country", "adapt_status", "file_fmt", "prod_short", "source",
              "archive_reason"):
        if c in fp:
            fp[c] = fp[c].astype("category")
    fp.to_parquet(FP_TABLE)
    return fp


# ------------------------------------------------------------------------------------------------------------- the check

IN_CMR = "In CMR"
OTHER_FILE = "Strip in CMR, not this file"
MISSING = "Missing from CMR"
STATUS = [IN_CMR, OTHER_FILE, MISSING]
COLORS = {IN_CMR: "#2a78d6", OTHER_FILE: "#1baf7a", MISSING: "#eb6834"}


def satellite_name(code) -> str:
    return SATELLITES.get(str(code), str(code))


def product_name(code) -> str:
    """Panchromatic, Multispectral, ...: what kind of image, whatever its processing level, so a map-ready GeoEye-1 strip
    counts as held when CMR has the basic version of it."""
    return PRODUCTS.get(str(code)[:1].upper(), "Other")


def cross_check(fp: pd.DataFrame, cmr: pd.DataFrame) -> pd.DataFrame:
    """One row per ADAPT image, with its status:
    In CMR                        CMR holds an image of exactly this name
    Strip in CMR, not this file   CMR has the same strip and product (pan or multispectral) under another order or part
    Missing from CMR              CMR has nothing of this strip in this product
    and `strip_in_cmr`: CMR holds anything of the strip at all."""
    out = fp.copy()
    out["satellite"] = out.sat.map(satellite_name).astype("category")
    out["product"] = out.prod_code.map(product_name).astype("category")
    in_cmr = out.scene_id.isin(cmr.scene_id)
    cmr_strip_product = cmr.catalog_id.astype(str) + "|" + cmr.prod_code.map(product_name).astype(str)
    strip_product = out.catalog_id.astype(str) + "|" + out["product"].astype(str)
    same_product = strip_product.isin(cmr_strip_product)
    out["status"] = pd.Categorical(np.where(in_cmr, IN_CMR, np.where(same_product, OTHER_FILE, MISSING)), categories=STATUS)
    out["strip_in_cmr"] = out.catalog_id.isin(cmr.catalog_id)
    out["year"] = out.time.dt.year
    return out


def strips(check: pd.DataFrame) -> pd.DataFrame:
    """One row per strip (catalog ID) and product, in the same three groups as images: In CMR if every image of it is,
    Missing if CMR has nothing of it in this product, otherwise in CMR but packaged differently. `removal` is the first
    path in REMOVAL_ORDER any of its images took; `file_sz` the strip's listed file sizes added up."""
    agg = dict(satellite=("satellite", "first"), time=("time", "min"), images=("scene_id", "size"), exact=("exact", "sum"),
               held=("held", "sum"),
               cloud=("cloudcover", "mean"), lat=("cent_lat", "mean"), lon=("cent_long", "mean"))
    for c, how in (("country", "first"), ("removal", "min"), ("file_sz", "sum")):
        if c in check:
            agg[c] = (c, how)
    s = (check.assign(held=check.status != MISSING, exact=check.status == IN_CMR).groupby(["catalog_id", "product"], observed=True).agg(**agg).reset_index())
    s["status"] = pd.Categorical(np.where(s.exact == s.images, IN_CMR, np.where(s.held == 0, MISSING, OTHER_FILE)), categories=STATUS)
    s = s.drop(columns=["exact", "held"])
    s["year"] = s.time.dt.year
    return s


# ----------------------------------------------------------------------------------------------------------- summaries

def table(check: pd.DataFrame, by, unit: str = "images") -> pd.DataFrame:
    """Counts by status, with the share missing, for any grouping (e.g. 'satellite', ['satellite', 'year'])."""
    t = check.groupby(by, observed=True).status.value_counts().unstack(fill_value=0)
    t = t.reindex(columns=[c for c in STATUS if c in t.columns])
    t.insert(0, f"{unit} on ADAPT", t.sum(axis=1))
    t["share missing"] = (t[MISSING] / t[f"{unit} on ADAPT"] * 100).round(1)
    return t


def headline(check: pd.DataFrame, strip_table: pd.DataFrame) -> str:
    """The result in two sentences, for anyone."""
    n, m = len(check), (check.status == MISSING).sum()
    sn, sm = len(strip_table), (strip_table.status == MISSING).sum()
    worst = table(check, "satellite").sort_values("share missing", ascending=False)
    gone = ", ".join(worst.index[worst["share missing"] >= 99.5].astype(str)) or "none"
    return (f"Of {n:,} images once on ADAPT, {m:,} ({m / n:.0%}) are not in NASA's Earthdata catalog (CMR). "
            f"By strip, {sm:,} of {sn:,} ({sm / sn:.0%}) have no image in CMR at all. Satellites missing entirely: {gone}.")


def missing_list(strip_table: pd.DataFrame, path: Optional[Path] = None) -> pd.DataFrame:
    """The strips to request again: one row per strip and product with no image in CMR, oldest first."""
    cols = ["catalog_id", "satellite", "product", "time", "images", "cloud", "lat", "lon", "country", "removal", "file_sz"]
    out = strip_table[strip_table.status == MISSING].sort_values("time")[[c for c in cols if c in strip_table]]
    if path:
        out.to_csv(path, index=False)
    return out


# --------------------------------------------------------------------------------------------------------------- plots

def _style():
    import matplotlib.pyplot as plt
    plt.rcParams.update({"axes.spines.top": False, "axes.spines.right": False, "axes.grid": True, "grid.color": "#e1e0d9",
                         "grid.linewidth": 0.6, "axes.axisbelow": True, "font.size": 10, "axes.titleweight": "bold",
                         "axes.titlesize": 11, "axes.titlelocation": "left", "legend.frameon": False})
    return plt


def _count_label(v, _=None) -> str:
    """Axis numbers people read at a glance: 0, 500, 1.5 k, 2 M."""
    return f"{v / 1e6:g} M" if abs(v) >= 1e6 else f"{v / 1e3:g} k" if abs(v) >= 1e3 else f"{v:g}"


def plot_by(check: pd.DataFrame, by: str = "satellite", unit: str = "images", title: Optional[str] = None):
    """Bars: the images (or strips) on ADAPT in each group of `by`, split by where they stand in CMR, with the share
    missing written beside. by='satellite' sorts by size; an ordered grouping such as 'removal' keeps its order."""
    plt = _style()
    t = table(check, by, unit)
    t = t.iloc[::-1] if getattr(check[by].dtype, "ordered", False) else t.sort_values(f"{unit} on ADAPT")
    cols = [c for c in STATUS if c in t.columns]
    fig, ax = plt.subplots(figsize=(9, 0.5 * len(t) + 1.6))
    left = np.zeros(len(t))
    for c in cols:
        ax.barh(t.index.astype(str), t[c], left=left, color=COLORS[c], label=c, height=0.62, edgecolor="white", linewidth=1)
        left += t[c].to_numpy()
    for y, (total, share) in enumerate(zip(t[f"{unit} on ADAPT"], t["share missing"])):
        ax.text(total, y, f"  {share:.0f}% missing", va="center", fontsize=9, color="#52514e")
    ax.set_xlabel(f"{unit.capitalize()} once on ADAPT")
    ax.xaxis.set_major_formatter(plt.FuncFormatter(_count_label))
    ax.set_xlim(0, t[f"{unit} on ADAPT"].max() * 1.22)
    ax.grid(axis="y", visible=False)
    ax.set_title(title or f"Which satellites' {unit} are missing from CMR", pad=26)
    ax.legend(loc="lower left", bbox_to_anchor=(0, 1.0), ncols=len(cols), fontsize=9)
    fig.tight_layout()
    return fig


def plot_by_year(check: pd.DataFrame, unit: str = "images", min_count: int = 1000):
    """One small chart per satellite: images by year of collection, split by status, on the same scale. Satellites with
    fewer than `min_count` are named in a note instead, as their bars would not show."""
    plt = _style()
    sizes = table(check, "satellite", unit)[f"{unit} on ADAPT"].sort_values(ascending=False)
    sats, small = sizes.index[sizes >= min_count], sizes[sizes < min_count]
    t = table(check, ["satellite", "year"], unit)
    cols = [c for c in STATUS if c in t.columns]
    years = range(int(check.year.min()), int(check.year.max()) + 1)
    n = len(sats)
    fig, axes = plt.subplots(n, 1, figsize=(9, 1.7 * n + 0.8), sharex=True, sharey=True)
    axes = np.atleast_1d(axes)
    for ax, sat in zip(axes, sats):
        part = t.loc[sat].reindex(years, fill_value=0)
        bottom = np.zeros(len(part))
        for c in cols:
            ax.bar(part.index, part[c], bottom=bottom, color=COLORS[c], width=0.8, label=c, edgecolor="white", linewidth=0.6)
            bottom += part[c].to_numpy()
        ax.set_title(str(sat), fontsize=10)
        ax.yaxis.set_major_formatter(plt.FuncFormatter(_count_label))
        ax.grid(axis="x", visible=False)
    axes[0].legend(loc="upper left", ncols=len(cols), bbox_to_anchor=(0, 1.55))
    note = "; ".join(f"{k} ({v:,} {unit})" for k, v in small.items())
    axes[-1].set_xlabel("Year collected" + (f"\nNot shown, too few to see: {note}" if note else ""))
    fig.supylabel(f"{unit.capitalize()} once on ADAPT", fontsize=10)
    fig.tight_layout()
    return fig


def plot_histograms(check: pd.DataFrame, satellites: Optional[Iterable[str]] = None, title: Optional[str] = None):
    """Are the missing images different? Cloud cover and viewing angle, in CMR against missing, each as a share of its group,
    optionally for some satellites only (a satellite missing entirely would otherwise set the shape of 'missing')."""
    plt = _style()
    if satellites is not None:
        check = check[check.satellite.isin(list(satellites))]
    fields = [(c, label, bins) for c, label, bins in
              [("cloudcover", "Cloud cover (%)", np.arange(0, 101, 5)), ("off_nadir", "Viewing angle from straight down (°)", np.arange(0, 46, 2.5))]
              if c in check and check[c].notna().any()]
    fig, axes = plt.subplots(1, len(fields), figsize=(4.8 * len(fields), 3.4), squeeze=False)
    for ax, (c, label, bins) in zip(axes[0], fields):
        v = check[c]
        for s in (IN_CMR, MISSING):
            x = v[check.status == s].dropna()
            if len(x):
                ax.hist(x, bins=bins, weights=np.full(len(x), 100 / len(x)), histtype="step", linewidth=2, color=COLORS[s], label=s)
        ax.set_xlabel(label)
        ax.set_ylabel("Share of images (%)")
    axes[0][0].legend()
    fig.suptitle(title or "Do the missing images differ from those in CMR?", x=0.01, ha="left", fontweight="bold", fontsize=11)
    fig.tight_layout()
    return fig


def _land(ax):
    """The world's land outline from the archive pages (x = lon + 180, y = 90 - lat), drawn faintly."""
    from matplotlib.path import Path as MPath
    from matplotlib.patches import PathPatch
    text = (Path(__file__).with_name("archive_dashboard_land.txt")).read_text().strip()
    verts, codes = [], []
    for ring in re.findall(r"M([^M]+)", text):
        pts = [tuple(map(float, p.split(","))) for p in ring.replace("Z", " ").replace("z", " ").split() if "," in p]
        if len(pts) > 2:
            verts += [(x - 180, 90 - y) for x, y in pts] + [(0, 0)]
            codes += [MPath.MOVETO] + [MPath.LINETO] * (len(pts) - 1) + [MPath.CLOSEPOLY]
    ax.add_patch(PathPatch(MPath(verts, codes), facecolor="#f3f2ee", edgecolor="#c3c2b7", linewidth=0.4, zorder=0))


def plot_map(strip_table: pd.DataFrame, cell: float = 2.0, what: str = "missing"):
    """World map on a grid of `cell` degrees. what='missing': how many strips are missing in each cell;
    what='share': the share of each cell's strips that is missing."""
    plt = _style()
    from matplotlib.colors import LogNorm
    s = strip_table.dropna(subset=["lat", "lon"])
    xi = np.floor((s.lon.clip(-180, 179.999) + 180) / cell).astype(int)
    yi = np.floor((s.lat.clip(-90, 89.999) + 90) / cell).astype(int)
    nx, ny = int(360 / cell), int(180 / cell)
    total = np.zeros((ny, nx)); miss = np.zeros((ny, nx))
    np.add.at(total, (yi, xi), 1)
    np.add.at(miss, (yi[s.status == MISSING], xi[s.status == MISSING]), 1)
    fig, ax = plt.subplots(figsize=(11, 5.0))
    _land(ax)
    extent = (-180, 180, -90, 90)
    if what == "share":
        grid = np.where(total > 0, miss / np.maximum(total, 1) * 100, np.nan)
        im = ax.imshow(grid, origin="lower", extent=extent, cmap="Oranges", vmin=0, vmax=100, interpolation="nearest", alpha=0.9)
        label, title = "Share of strips missing (%)", "Where the strips once on ADAPT are missing from CMR, as a share"
    else:
        grid = np.where(miss > 0, miss, np.nan)
        im = ax.imshow(grid, origin="lower", extent=extent, cmap="Oranges", norm=LogNorm(vmin=1, vmax=max(np.nanmax(grid), 10)),
                       interpolation="nearest", alpha=0.9)
        label, title = f"Strips missing per {cell:g}° cell", "Where the strips missing from CMR were collected"
    ax.set_xlim(-180, 180); ax.set_ylim(-60, 85); ax.set_aspect("equal")
    ax.grid(False)
    ax.set_xticks([]); ax.set_yticks([])
    for spine in ax.spines.values():
        spine.set_visible(False)
    bar = fig.colorbar(im, ax=ax, shrink=0.7, pad=0.01, label=label)
    if what != "share":
        bar.ax.yaxis.set_major_formatter(plt.FuncFormatter(_count_label))
        bar.ax.yaxis.set_minor_formatter(plt.NullFormatter())
    ax.set_title(title)
    fig.tight_layout()
    return fig


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "harvest":
        harvest_cmr()
        cmr_holdings(rebuild=True)
    elif len(sys.argv) > 1 and sys.argv[1] == "cmr_table":
        t = cmr_holdings(rebuild=True)
        print(len(t), "images;", t.scene_id.duplicated().sum(), "names held twice;", t.sat.isna().sum(), "unparsed")
