"""Thumbnail viewer for a selection saved on the Archive First Look page: the next step in choosing Candidate Acquisitions.

Save a selection on a first-look tab (a .zip with its CSV and its JSON record), then run:

    python lib/thumbnail_viewer.py satellogic-aleph-1_202601to202611_006sites_20261112_1e9862.zip

(a CSV on its own, as the page downloaded before selections, still works). The page is written next to the selection and, in a
notebook, shown right there in the output. It shows the selection it came from (its ID, note and limits), a running count of what
is kept at each site against the site's minimum, and a reason for each drop.

"Save review" writes the next record in the chain next to the selection .zip: <selection>_review_<YYYYMMDD>_<id>_kept.csv (the kept
acquisitions: the purchase list) and <selection>_review_<YYYYMMDD>_<id>.json (every decision, with the whole selection record), so a
purchase list can be traced back to the thumbnails and the limits behind it. Opening the page again restores the latest review
saved there. Saving next to the selection needs the page shown in a notebook (build() does it, or show(page)): a page opened from
JupyterLab's file browser is sandboxed by Jupyter and can only download the review as a .zip.

Each acquisition is looked up in its vendor's catalog at its site and date, and the vendor's preview image is fetched with your
credentials. The result is ONE private HTML file (images inside it, so it opens anywhere, JupyterLab included): a card per
acquisition showing the site up close, Keep and Drop buttons, a map with the whole preview over imagery, and an export of what you
kept. Nothing is published: vendor previews need your login and may not be shared publicly.

Placement: Vantor's previews are GeoTIFFs and sit exactly. The other vendors' previews are plain images, placed on the scene's
bounding box, which is close for north-up products but approximate.
"""
from __future__ import annotations

import base64
import io
import json
import sys
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np
import pandas as pd
import requests
from PIL import Image, ImageDraw
from tqdm import tqdm   # plain text bar, as in multistac: widget bars fail where ipywidgets is missing

sys.path.insert(0, str(Path(__file__).parent))
import jupyter_page  # noqa: E402
import multistac  # noqa: E402
import stac_auth  # noqa: E402
from archive_dashboard import load_sites, vendor_palette  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
OUT = Path("/explore/nobackup/people/pmontesa/multistac/thumbnails")
TEMPLATE = Path(__file__).with_name("thumbnail_viewer_template.html")

# First-look tab (the CSV name starts with it) -> where its previews are: provider, collections, preview assets by preference.
# Airbus and EarthDaily: ready for when their catalog access starts (stac_providers.yaml, enabled: false until then); check the
# collection and preview asset names against their catalogs then.
SOURCES = {
    "hydrosat": dict(vendor="Hydrosat", constellation="VanZyl", provider="hydrosat", collections=["vz-l1b", "vz-l1b-night"],
                     assets=["THUMBNAIL", "PREVIEW"]),
    # Kuva: one quicklook per capture, the same at every level: L1C, else L1B (some captures are only at L1B)
    "kuva": dict(vendor="Kuva Space", constellation="Hyperfield", provider="kuva", collections=["L1C"], fallback=["L1B"],
                 assets=["quicklook"]),
    "satellogic": dict(vendor="Satellogic", constellation="Aleph-1", provider="satellogic", collections=["quickview-visual"],
                       assets=["preview", "thumbnail"]),
    "legion": dict(vendor="Vantor", constellation="Legion", provider="vantor", collections=["lg01", "lg02", "lg03", "lg04", "lg05", "lg06"],
                   assets=["browse"]),
    "worldview": dict(vendor="Vantor", constellation="WorldView", provider="vantor", collections=["wv02", "wv03-vnir"], assets=["browse"]),
    "planet": dict(vendor="Planet", constellation="SuperDove", provider="planet", collections=["PSScene", "PelicanScene", "TanagerScene"], assets=["thumbnail"]),
    "airbus": dict(vendor="Airbus", constellation="Pleiades, Pleiades Neo, SPOT", provider="airbus", collections=None,
                   assets=["quicklook", "thumbnail"]),
    "earthdaily": dict(vendor="EarthDaily", constellation="EDC", provider="earthdaily", collections=None, assets=["thumbnail"]),
}
MAX_ITEMS = 16      # scenes or tiles of one acquisition drawn at most, those covering most of the site first
CROP_PX = 360       # longest side of the close-up of the site
WHOLE_PX = 640      # longest side of the whole preview (shown on the map)


# --- catalog lookup ---------------------------------------------------------------------------------------------------------

def _overlap(items: pd.DataFrame, site_geom) -> list:
    """How much of the site each item covers, in square degrees: only compared within one site, so degrees rank them fine."""
    return [g.intersection(site_geom).area if g is not None else 0.0 for g in items.geometry]


def _matches(found: pd.DataFrame, row, site_geom) -> tuple:
    """The catalog items of one CSV acquisition: by its ID, else (Legion: CSDA names a pass differently) same sensor and date."""
    hit = found[found.acquisition_id.astype(str) == str(row.acquisition_id)]
    how = "id"
    if hit.empty and len(found):
        day = pd.to_datetime(found.datetime, utc=True, errors="coerce").dt.strftime("%Y-%m-%d")
        same = found[(found.sensor.astype(str).str.upper() == str(row.sensor).upper()) & (day == row.date)]
        if len(same):
            best = same.assign(_o=_overlap(same, site_geom)).groupby("acquisition_id")._o.sum().idxmax()
            hit, how = same[same.acquisition_id == best], "sensor and date"
    if len(hit):
        hit = hit.assign(_o=_overlap(hit, site_geom)).sort_values("_o", ascending=False).head(MAX_ITEMS)
    return hit, how


def _search(source: dict, site, date: str, wanted=()) -> pd.DataFrame:
    """The catalog items at the site around the date; when none of the `wanted` acquisition IDs are among them, the source's
    `fallback` collections are searched too (Kuva: a capture that is only at L1B)."""
    day = pd.Timestamp(date)
    if source["provider"] == "kuva":
        multistac.get_provider("kuva").quicklooks = True       # Kuva sends its previews inside the search results
    found, wanted = None, {str(w) for w in wanted}
    for collections in [source["collections"]] + ([source["fallback"]] if source.get("fallback") else []):
        more = multistac.search(site, f"{day - pd.Timedelta(days=1):%Y-%m-%d}", f"{day + pd.Timedelta(days=1):%Y-%m-%d}",
                                {source["provider"]: collections}, include_assets=True, compact=False, progress=False,
                                max_workers=2).gdf
        found = more if found is None or not len(found) else pd.concat([found, more]) if len(more) else found
        have = set(found.acquisition_id.astype(str)) if len(found) else set()
        if not wanted or wanted <= have:
            break
    return found.drop_duplicates("id") if len(found) else found


# --- images -----------------------------------------------------------------------------------------------------------------

def _get(session, url: str, headers: dict) -> Optional[bytes]:
    if url.startswith("data:"):                              # inline in the catalog item (Kuva's quicklooks): no download
        return base64.b64decode(url.split(",", 1)[1])
    signed = "X-Amz-" in url or "Signature=" in url        # a signed link carries its own access; a login header would break it
    for _ in range(3):
        try:
            r = session.get(url, headers={} if signed else headers, timeout=60)
            if r.ok:
                return r.content
            if r.status_code < 500 and r.status_code != 429:
                return None
        except requests.RequestException:
            pass
    return None


def _decode(data: bytes, geometry) -> Optional[tuple]:
    """(RGBA image, (west, south, east, north), exact placement?)"""
    if data[:4] in (b"II*\x00", b"MM\x00*"):                 # GeoTIFF: read in lon/lat
        import rasterio
        from rasterio.io import MemoryFile
        from rasterio.vrt import WarpedVRT
        with MemoryFile(data) as mem, mem.open() as src, WarpedVRT(src, crs="EPSG:4326") as vrt:
            bands = vrt.read(list(range(1, min(vrt.count, 3) + 1)), masked=True)
            bounds = tuple(vrt.bounds)
        bands = np.ma.concatenate([bands] * 3) if bands.shape[0] == 1 else bands
        if bands.dtype != np.uint8:
            lo, hi = np.percentile(bands.compressed(), [2, 98]) if bands.count() else (0, 1)
            bands = np.ma.clip((bands - lo) / max(hi - lo, 1e-9) * 255, 0, 255)
        alpha = (~np.ma.getmaskarray(bands).any(0) & (bands.filled(0).sum(0) > 0)) * 255
        rgba = np.dstack([bands.filled(0).astype(np.uint8).transpose(1, 2, 0), alpha.astype(np.uint8)])
        return Image.fromarray(rgba, "RGBA"), bounds, True
    try:
        image = Image.open(io.BytesIO(data)).convert("RGBA")
    except Exception:
        return None
    pixels = np.asarray(image).copy()
    pixels[..., 3] = np.where(pixels[..., :3].max(-1) <= 2, 0, pixels[..., 3])   # black no-data edges see through to what is below
    image = Image.fromarray(pixels, "RGBA")
    filled = image.getchannel("A").getbbox()       # some previews pad the scene (Planet's are square): its data spans the footprint
    return (image.crop(filled) if filled else image), tuple(geometry.bounds), False


def _compose(pieces: List[tuple], extent: tuple, longest: int, enlarge: bool = False) -> Optional[Image.Image]:
    """Place images by their lon/lat bounds on one canvas over `extent`, at the finest resolution available up to `longest` px.
    With `enlarge`, a coarse preview is also scaled up to `longest` px (the site close-up from Kuva's 128 px quicklooks would
    otherwise be a few pixels, too small to draw the site outline on)."""
    w, s, e, n = extent
    shrink = np.cos(np.radians((s + n) / 2))                  # a degree of longitude is shorter away from the equator
    finest = min((b[3] - b[1]) / im.height for im, b, _ in pieces)
    width, height = (e - w) * shrink / finest, (n - s) / finest
    scale = longest / max(width, height) if enlarge else min(1.0, longest / max(width, height))
    width, height = max(1, round(width * scale)), max(1, round(height * scale))
    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    for image, (bw, bs, be, bn), _ in reversed(pieces):        # the item covering most of the site last, on top
        cw, cs, ce, cn = max(w, bw), max(s, bs), min(e, be), min(n, bn)
        if ce <= cw or cn <= cs:
            continue
        sx, sy = image.width / (be - bw), image.height / (bn - bs)
        part = image.crop((round((cw - bw) * sx), round((bn - cn) * sy), round((ce - bw) * sx), round((bn - cs) * sy)))
        tx, ty = width / (e - w), height / (n - s)
        box = (round((cw - w) * tx), round((n - cn) * ty), round((ce - w) * tx), round((n - cs) * ty))
        if box[2] > box[0] and box[3] > box[1] and part.width and part.height:
            canvas.alpha_composite(part.resize((box[2] - box[0], box[3] - box[1]), Image.BILINEAR), box[:2])
    return canvas if canvas.getbbox() else None


def _outline(image: Image.Image, extent: tuple, geometry) -> Image.Image:
    w, s, e, n = extent
    draw = ImageDraw.Draw(image)
    polygons = getattr(geometry, "geoms", [geometry])
    for poly in polygons:
        xy = [((x - w) / (e - w) * image.width, (n - y) / (n - s) * image.height) for x, y in poly.exterior.coords]
        draw.line(xy, fill=(0, 0, 0, 255), width=4)
        draw.line(xy, fill=(255, 255, 255, 255), width=2)
    return image


def _jpeg(image: Image.Image) -> str:
    flat = Image.new("RGB", image.size, (58, 58, 56))
    flat.paste(image, mask=image.split()[3])
    buffer = io.BytesIO()
    flat.save(buffer, "JPEG", quality=80)
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode()


def _site_extent(geometry) -> tuple:
    w, s, e, n = geometry.bounds
    pad = max((e - w), (n - s), 0.02) * 0.5                   # the site and half its size around it, at least ~1 km
    return w - pad, s - pad, e + pad, n + pad


# --- one acquisition --------------------------------------------------------------------------------------------------------

def preview(source: dict, session, headers: dict, row, site, found: pd.DataFrame) -> dict:
    site_geom = site.geometry.iloc[0]
    out = {"found": 0, "how": None, "exact": None, "crop": None, "whole": None, "bounds": None}
    if found is None or found.empty or not source["assets"]:
        return out
    items, how = _matches(found, row, site_geom)
    out.update(found=int(len(items)), how=how)
    pieces = []
    for _, item in items.iterrows():
        href = next((item.get(f"asset_{a}_href") for a in source["assets"]
                     if isinstance(item.get(f"asset_{a}_href"), str) and item.get(f"asset_{a}_href").startswith(("http", "data:"))), None)
        if not href:
            continue
        data = _get(session, href, headers)
        decoded = _decode(data, item.geometry) if data else None
        if decoded:
            pieces.append(decoded)
    if not pieces:
        return out
    extent = _site_extent(site_geom)
    crop = _compose(pieces, extent, CROP_PX, enlarge=True)
    whole_extent = (min(b[0] for _, b, _ in pieces), min(b[1] for _, b, _ in pieces),
                    max(b[2] for _, b, _ in pieces), max(b[3] for _, b, _ in pieces))
    whole = _compose(pieces, whole_extent, WHOLE_PX)
    out.update(exact=all(x for _, _, x in pieces),
               crop=_jpeg(_outline(crop, extent, site_geom)) if crop else None,
               whole=None if whole is None else "data:image/png;base64," + base64.b64encode(_png(whole)).decode(),
               bounds=[[whole_extent[1], whole_extent[0]], [whole_extent[3], whole_extent[2]]])
    return out


def _png(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.quantize(255, method=Image.FASTOCTREE).save(buffer, "PNG", optimize=True)   # keeps the transparent edges
    return buffer.getvalue()


# --- the page ---------------------------------------------------------------------------------------------------------------

def tab_of(name: str) -> str:
    """The SOURCES key of a first-look tab key or download name: satellogic-aleph-1, legion-legion, vantor-worldview_..."""
    name = Path(name).name.lower()
    if name.startswith("vantor"):
        return "worldview" if "worldview" in name else "legion"
    return name.split("-")[0].split("_")[0]


def show(page, height: str = "88vh"):
    """Show a viewer page in the notebook output, where Save review can write next to the selection."""
    jupyter_page.show(page, height)


def refresh(page) -> Path:
    """Put the current page code (thumbnail_viewer_template.html) into an existing viewer page, keeping its previews: no catalog
    searches or downloads. Reviews are saved next to its selection .zip when that sits beside the page, else next to the page."""
    page = Path(page)
    html = page.read_text(encoding="utf-8")
    tag = "const DATA = "
    start = html.index(tag) + len(tag)
    data = json.loads(html[start:html.index(";\n", start)])
    zipped = page.with_name(f"{data['title']}.zip")
    data.setdefault("input", zipped.name if zipped.exists() else page.name)
    data["input_dirs"] = jupyter_page.candidates(page.parent)
    page.write_text(TEMPLATE.read_text(encoding="utf-8").replace("/*DATA*/null", json.dumps(data, separators=(",", ":")).replace("</", "<\\/")),
                    encoding="utf-8")
    return page


def read_selection(path) -> tuple:
    """(rows, selection record or None, name) from a saved selection: its .zip, its .csv or its .json (the other file beside it),
    or an older first-look CSV with no record."""
    path = Path(path)
    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            csvs, jsons = [n for n in names if n.endswith(".csv")], [n for n in names if n.endswith(".json")]
            if not csvs:
                raise ValueError(f"{path.name} has no CSV: is it a selection saved on the Archive First Look page?")
            rows = pd.read_csv(io.BytesIO(z.read(csvs[0])), dtype=str).fillna("")
            record = json.loads(z.read(jsons[0])) if jsons else None
        return rows, record, Path(csvs[0]).stem
    csv, js = path.with_suffix(".csv"), path.with_suffix(".json")
    if not csv.exists():
        raise ValueError(f"No CSV next to {path.name}: give the selection's .zip or .csv")
    return pd.read_csv(csv, dtype=str).fillna(""), json.loads(js.read_text()) if js.exists() else None, csv.stem


def build(selection, out: Optional[Path] = None, tab: Optional[str] = None, limit: Optional[int] = None,
          sites=None, site_name_field: str = "Site Name", workers: int = 1, display: Optional[bool] = None) -> Path:
    """Look up every acquisition in `selection` (a first-look selection .zip, or its CSV) and write the viewer page next to it
    (in OUT if the selection is inside the repository, which is public). Returns its path. In a notebook the page is also shown
    in the output (display=False to skip), where Save review writes the review next to the selection.
    The sites are the first-look page's (archive_dashboard.load_sites) unless `sites` names a sites file.

    One acquisition at a time by default: the vendor APIs slow down sharply when asked in parallel (Hydrosat: 7 s for 5 one at a
    time, over 3 minutes four at a time)."""
    rows, record, name = read_selection(selection)
    catalog = (record or {}).get("catalog", {})
    tab = tab or tab_of(catalog.get("tab") or name)
    if tab not in SOURCES:
        raise ValueError(f"Can't tell the vendor from {name}; pass tab= one of {sorted(SOURCES)}")
    source = dict(SOURCES[tab])
    if not multistac.get_provider(source["provider"]).profile.get("enabled", True):
        raise ValueError(f"{source['vendor']} catalog access is not set up yet: enable '{source['provider']}' in lib/stac_providers.yaml")
    if catalog.get("constellation"):
        source["constellation"] = catalog["constellation"]
    elif tab == "planet" and "tanager" in name.lower():
        source["constellation"] = "Tanager"
    elif tab == "planet" and "pelican" in name.lower():
        source["constellation"] = "Pelican"
    if limit:
        rows = rows.head(limit)
    site_table = load_sites() if sites is None else multistac.load_sites(str(sites), site_name_field=site_name_field)
    missing = sorted(set(rows.site) - set(site_table.site_name))
    if missing:
        print("Sites not in the sites file, skipped:", ", ".join(missing))
        rows = rows[~rows.site.isin(missing)]
    session = requests.Session()
    headers = stac_auth.make_auth(multistac.get_provider(source["provider"]).profile).headers() if source["assets"] else {}

    groups = list(rows.groupby(["site", "date"]).groups.items())   # one catalog search per site and day
    results: Dict[int, dict] = {}

    def run(group):
        (site_name, date), index = group
        site = site_table[site_table.site_name == site_name]
        try:
            found = _search(source, site, date, rows.loc[index].acquisition_id) if source["assets"] else None
        except Exception as error:                       # a failed search shows as "not found" on its cards
            tqdm.write(f"  search failed: {site_name} {date}: {str(error)[:120]}")   # printed above the bar
            found = None
        return {i: preview(source, session, headers, rows.loc[i], site, found) for i in index}

    with ThreadPoolExecutor(max_workers=workers) as pool, \
            tqdm(total=len(rows), desc=f"{source['vendor']} previews", unit="acq") as bar:
        for part in pool.map(run, groups):
            results.update(part)
            bar.update(len(part))
            bar.set_postfix(found=sum(1 for r in results.values() if r["crop"]), refresh=False)

    sites_used = site_table[site_table.site_name.isin(rows.site)]
    outlines = {r.site_name: [[[round(y, 5), round(x, 5)] for x, y in p.exterior.coords] for p in getattr(r.geometry, "geoms", [r.geometry])]
                for r in sites_used.itertuples()}
    cards = [dict(row=rows.loc[i].to_dict(), **results.get(i, {})) for i in rows.index]
    folder = Path(selection).resolve().parent
    data = {"title": name, "tab": tab, "selection": record, "limited": bool(limit),
            "input": Path(selection).name, "input_dirs": jupyter_page.candidates(Path(selection).parent), "vendor": source["vendor"], "constellation": source["constellation"],
            "palette": vendor_palette(source["vendor"]),
            "columns": list(rows.columns), "cards": cards, "sites": outlines, "has_previews": bool(source["assets"]),
            "made": f"{pd.Timestamp.today():%-d %b %Y}"}
    public = folder == REPO or REPO in folder.parents
    out = Path(out) if out else (OUT if public else Path(selection).parent) / f"{name}_thumbnails.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    page = TEMPLATE.read_text(encoding="utf-8").replace("/*DATA*/null", json.dumps(data, separators=(",", ":")).replace("</", "<\\/"))
    out.write_text(page, encoding="utf-8")
    shown = sum(1 for c in cards if c.get("crop"))
    print(f"{out}  {out.stat().st_size / 1e6:.1f} MB  {shown} of {len(cards)} acquisitions with a preview")
    if display if display is not None else jupyter_page.in_kernel():
        show(out)
    return out


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("selection", help="a selection saved on the Archive First Look page (.zip), or its CSV")
    parser.add_argument("--out", help="output HTML (default: next to the selection, <selection name>_thumbnails.html)")
    parser.add_argument("--tab", choices=sorted(SOURCES), help="vendor, if it can't be told from the selection")
    parser.add_argument("--limit", type=int, help="only the first N acquisitions (candidates come first), e.g. for a quick look")
    args = parser.parse_args()
    build(args.selection, args.out, args.tab, args.limit)
