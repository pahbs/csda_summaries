"""The footprints map page (html/footprints_csda_map.html), from notebooks/footprint_CSDA_eval_all_data.ipynb.

    import footprints_page
    footprints_page.write(acquisitions, sites, OUT_HTML, whats_new=whats_new, whats_new_text=WHATS_NEW_TEXT,
                          whats_new_title='What is new since 11/17/26', new_ids=set(new_acq.acquisition_id), updated=RUN_DATE)

One outline per acquisition, colored by constellation in its company's colors (the archive tools' palettes); site AOIs and
25 km rings dashed and unfilled, so the map underneath stays readable however many footprints overlap. The page lists every
footprint under a click (lib/footprints_map_template.html), so overlapping footprints, in one layer or several, can all be read.
"""
from __future__ import annotations

import html as html_lib
import json
import math
from pathlib import Path
from typing import Iterable, Optional

import numpy as np
import pandas as pd
import shapely
from shapely.geometry import mapping

TEMPLATE = Path(__file__).with_name("footprints_map_template.html")
VENDOR_NAME = {"Maxar": "Vantor"}                       # shown as the company is called now
CONSTELLATION_NAME = {"Pleiades": "Pléiades", "Pleiades Neo": "Pléiades Neo"}
RAMP_STEPS = [4, 6, 2, 5, 3]                            # palette steps for a company's 1st, 2nd, ... constellation
DARK_STEP = {"Pixxel": 6}                               # on dark basemaps; Pixxel's step 4 is the same light blue as Vantor's
SIMPLIFY_DEG = 0.0002                                   # about 20 m: far below any footprint's size
SITE_SIMPLIFY_DEG = 0.0005


def _round_coords(geom, nd: int = 5) -> dict:
    g = mapping(geom)

    def r(c):
        return [r(x) for x in c] if isinstance(c[0], (list, tuple)) else [round(c[0], nd), round(c[1], nd)]
    return {"type": g["type"], "coordinates": r(g["coordinates"])}


def _num(v, nd: int = 0):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(x) else (round(x) if nd == 0 else round(x, nd))


def _text(v) -> str:
    s = "" if v is None else str(v)
    return "" if s.lower() in ("nan", "none", "") else s


def _groups(acq: pd.DataFrame) -> pd.DataFrame:
    """One row per affiliation and constellation, ordered by company, with its color."""
    from archive_dashboard import vendor_palette
    g = acq.groupby(["affiliation", "constellation"]).size().rename("n").reset_index()
    g["vendor"] = g.affiliation.map(lambda a: VENDOR_NAME.get(a, a))
    g = g.sort_values(["vendor", "constellation"]).reset_index(drop=True)
    colors, colors_dark = [], []
    for vendor, rows in g.groupby("vendor", sort=False):
        pal = vendor_palette(vendor)   # "dark": the same steps, lighter, for dark basemaps
        steps = [RAMP_STEPS[k % len(RAMP_STEPS)] for k in range(len(rows))]
        colors += [pal["light"][s] for s in steps] if len(rows) > 1 else [pal["color"]]
        colors_dark += [pal["dark"][s] for s in steps] if len(rows) > 1 else [pal["dark"][DARK_STEP.get(vendor, 4)]]
    g["color"], g["color_dark"] = colors, colors_dark
    return g


def _ring_m(geom, extra_km: float) -> float:
    """Radius (m) of a circle around the site's center that holds its AOI plus `extra_km`."""
    c = geom.centroid
    xy = np.asarray(geom.exterior.coords if geom.geom_type == "Polygon" else
                    [p for part in geom.geoms for p in part.exterior.coords])
    lat0 = math.radians(c.y)
    dx = (xy[:, 0] - c.x) * 111.32 * math.cos(lat0)
    dy = (xy[:, 1] - c.y) * 110.57
    return float((np.hypot(dx, dy).max() + extra_km) * 1000)


def whats_new_html(whats_new: Optional[pd.DataFrame], text: str, title: str) -> str:
    """The card above the map: the summary sentence and, when there is something new, the table by site (a row zooms to its site)."""
    if not title:
        return ""
    table = ""
    if whats_new is not None and len(whats_new):
        cols = list(whats_new.columns)
        num = [c.startswith("New") for c in cols]
        cls = lambda n: ' class="num"' if n else ""
        head = "".join(f"<th{cls(n)}>{html_lib.escape(c)}</th>" for c, n in zip(cols, num))
        rows = []
        for _, r in whats_new.iterrows():
            site = _text(r.get("Site"))
            attr = f' data-site="{html_lib.escape(site)}" title="Go to {html_lib.escape(site)}"' if site and site != "(no site)" else ""
            rows.append(f"<tr{attr}>" + "".join(f"<td{cls(n)}>{html_lib.escape(_text(r[c]))}</td>"
                                               for c, n in zip(cols, num)) + "</tr>")
        table = f"<div class=\"tablewrap\"><table><thead><tr>{head}</tr></thead><tbody>{''.join(rows)}</tbody></table></div>"
    return (f"<section class=\"whatsnew\" id=\"whatsnew\" aria-label=\"What is new\"><h2>{html_lib.escape(title)}</h2>"
            f"<p>{html_lib.escape(text)}</p>{table}"
            f"<button type=\"button\" class=\"closebtn\" title=\"Hide until the next update\" aria-label=\"Hide what is new\">×</button></section>")


def write(acq, sites, out_html, whats_new: Optional[pd.DataFrame] = None, whats_new_text: str = "", whats_new_title: str = "",
          new_ids: Iterable[str] = (), updated: Optional[str] = None, ring_km: float = 25, site_name_col: str = "Site Name") -> Path:
    """Write the page. `acq`: one row per acquisition (EPSG:4326) with affiliation, constellation, sensor, acquisition_id,
    acquisition_datetime, image_type, product_level, radiometric_type, cloud_percent, gsd, view_angle and Site_Primary or sites;
    `sites`: the AOIs (EPSG:4326, `site_name_col`)."""
    acq = acq.to_crs(4326) if acq.crs and acq.crs.to_epsg() != 4326 else acq
    sites = sites.to_crs(4326) if sites.crs and sites.crs.to_epsg() != 4326 else sites
    acq = acq[acq.geometry.notna() & ~acq.geometry.is_empty].copy()
    groups = _groups(acq)
    gi = {(a, c): k for k, (a, c) in enumerate(zip(groups.affiliation, groups.constellation))}
    new_ids = {str(x) for x in new_ids}
    geoms = shapely.simplify(acq.geometry.values, SIMPLIFY_DEG, preserve_topology=True)
    site_col = "sites" if "sites" in acq else "Site_Primary"
    feats = []
    for (_, r), geom in zip(acq.iterrows(), geoms):
        t = pd.to_datetime(r.get("acquisition_datetime"), errors="coerce", utc=True)
        feats.append(dict(
            g=gi[(r.affiliation, r.constellation)], id=_text(r.acquisition_id), sensor=_text(r.get("sensor")),
            date=f"{t:%Y-%m-%d %H:%M} UTC" if pd.notna(t) else "", site=_text(r.get(site_col)).replace("Not CSDA Eval Site", ""),
            type=_text(r.get("image_type")), level=_text(r.get("product_level")), rad=_text(r.get("radiometric_type")),
            cloud=_num(r.get("cloud_percent")), view=_num(r.get("view_angle"), 1), gsd=_num(r.get("gsd"), 2),
            new=int(_text(r.acquisition_id) in new_ids), geom=_round_coords(geom)))
    # acquisitions per site, for the site finder
    names = acq[site_col].astype(str).str.split(r",\s*").explode()
    per_site = names.value_counts()
    site_rows = []
    s_ok = sites[sites.geometry.notna() & ~sites.geometry.is_empty]
    for name, geom in zip(s_ok[site_name_col], s_ok.geometry):
        c = geom.centroid
        site_rows.append(dict(name=str(name), lat=round(c.y, 5), lon=round(c.x, 5), ring_m=round(_ring_m(geom, ring_km)),
                              n=int(per_site.get(str(name), 0)),
                              geom=_round_coords(shapely.simplify(geom, SITE_SIMPLIFY_DEG, preserve_topology=True))))
    updated = updated or f"{pd.Timestamp.today():%Y-%m-%d}"
    data = dict(updated=f"{pd.Timestamp(updated):%-d %b %Y}",
                groups=[dict(vendor=r.vendor, constellation=CONSTELLATION_NAME.get(r.constellation, r.constellation), color=r.color,
                             color_dark=r.color_dark, n=int(r.n))
                        for r in groups.itertuples()],
                footprints=feats, sites=site_rows, new_count=int(sum(f["new"] for f in feats)))
    page = (TEMPLATE.read_text(encoding="utf-8")
            .replace("{{WHATS_NEW}}", whats_new_html(whats_new, whats_new_text, whats_new_title))
            .replace("{{DATA}}", json.dumps(data, separators=(",", ":"), ensure_ascii=False).replace("</", "<\\/")))
    assert "{{" not in page, "a placeholder was not filled"
    out = Path(out_html)
    out.write_text(page, encoding="utf-8")
    print(f"{out}: {len(feats)} acquisitions in {len(groups)} constellations, {len(site_rows)} sites, "
          f"{data['new_count']} new; {out.stat().st_size / 1e6:.1f} MB")
    return out
