"""How evenly each constellation's archive covers land: Gini coefficients and Lorenz curves of imaging days.

Reads the published archive density data (the data repository's archive_density/ folders, and the group metadata
embedded in html/archive_density.html) and writes, for one 12-month window:

    archive_gini_by_constellation_<window>.csv    per-constellation statistics
    fig_gini_land_cells_<window>.png              Gini over all land cells and over imaged cells, with reach
    fig_lorenz_civil_commercial_<window>.png      Lorenz curves, civil and commercial small multiples
    fig_lorenz_how_to_read.png                    how to read a Lorenz curve, on made-up constellations
    fig_month_maps_<YYYYMM>.png                   with --maps: one map per constellation of days imaged in a month

Method
- A cell's value is its number of days with at least one acquisition, summed over the 12 months ("days" frames).
- Constellations: every one on the density page with day counts, except any in LEFT_OUT (a vendor whose full archive is not
  visible yet; Kuva was until 15 Dec 2026) and any with no acquisition on land in the window (IKONOS, QuickBird, the retired Doves).
  Civil = USGS / NASA and ESA.
- Land cells: 0.5-degree cells between 60S and 75N that Landsat 8/9 imaged in at least 6 of the 12 months.
- Gini over all land cells counts never-imaged cells as 0; "imaged cells only" drops them. It measures evenness across
  space: each cell's days are totalled over the window, so when in the year a cell was imaged does not enter.
- Lorenz curves rank cells from most to least imaged; the shaded gap from the diagonal is half the Gini.
- Cloud cover is not considered.

    python lib/archive_concentration.py                     # latest 12 complete months
    python lib/archive_concentration.py --end 2026-11 --out docs/notes/archive_concentration
    python lib/archive_concentration.py --maps 2026-08          # also the month maps for August 2026

The data repository is ../csda_summaries_data, or CSDA_DATA_REPO (see lib/data_repo.py).
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.gridspec import GridSpec
from matplotlib.lines import Line2D

REPO = Path(__file__).resolve().parents[1]
DATA_REPO = Path(os.environ.get("CSDA_DATA_REPO", REPO.parent / "csda_summaries_data"))
PAGE = REPO / "html" / "archive_density.html"
NCOL, NROW = 720, 360
NC = NCOL * NROW
CIV, COM = "#2a78d6", "#eb6834"   # the density page's civil and commercial colors
MARKER = {"Civil": "s", "Commercial": "o"}
CIVIL_OWNERS = {"USGS / NASA", "ESA"}
LEFT_OUT = set()                   # vendors whose full archive is not visible yet (Kuva until 15 Dec 2026)

LABELS = {   # data key: label used in tables and figures (a constellation not listed keeps the page's name)
    "landsat-landsat-8-and-9": "Landsat 8/9", "sentinel2-sentinel-2": "Sentinel-2",
    "planet-superdove": "SuperDove", "planet-pelican": "Pelican", "planet-tanager": "Tanager",
    "planet-skysat": "SkySat", "planet-dove-r": "Dove-R", "planet-dove-classic": "Dove-Classic",
    "hydrosat-vanzyl": "Hydrosat VanZyl", "vantor-legion": "Legion", "vantor-worldview-2": "WorldView-2",
    "vantor-worldview-3": "WorldView-3", "vantor-geoeye-1": "GeoEye-1", "airbus-pleiades": "Pléiades",
    "airbus-pleiades-neo": "Pléiades Neo", "airbus-spot-6-7": "SPOT 6/7", "satellogic-aleph-1": "Satellogic Aleph-1",
    "kuva-hyperfield": "Kuva Hyperfield",
}
LANDSAT = "landsat-landsat-8-and-9"
SHORT = {"Hydrosat VanZyl": "Hydrosat", "Satellogic Aleph-1": "Satellogic", "Kuva Hyperfield": "Kuva"}
STYLE = {"font.size": 9, "axes.labelsize": 9, "axes.titlesize": 9, "xtick.labelsize": 7, "ytick.labelsize": 7,
         "legend.fontsize": 8, "legend.frameon": False, "axes.spines.top": False, "axes.spines.right": False,
         "xtick.direction": "out", "ytick.direction": "out", "axes.titlelocation": "left",
         "savefig.dpi": 400, "savefig.bbox": "tight", "pdf.fonttype": 42}


def page_data() -> dict:
    html = PAGE.read_text(encoding="utf-8")
    tag = '<script type="application/json" id="data">'
    i = html.index(tag) + len(tag)
    return json.loads(html[i:html.index("</script>", i)].replace("<\\/", "</"))


def constellations() -> pd.DataFrame:
    """The constellations on the density page that have day counts (no combined groups, no pending vendors), minus LEFT_OUT."""
    rows = []
    for t in page_data()["tabs"]:
        if t.get("pending") or t.get("hidden") or t["vendor"] in LEFT_OUT:
            continue
        for g in t["groups"]:
            if g.get("parts") or not g.get("has_days"):
                continue
            rows.append(dict(key=g["key"], name=LABELS.get(g["key"], g["constellation"]), owner=t["vendor"],
                             sector="Civil" if t["vendor"] in CIVIL_OWNERS else "Commercial"))
    return pd.DataFrame(rows)


def window(end: str | None) -> list:
    """12 months ending at `end` (YYYY-MM); default: the month before the page's partial month."""
    if end is None:
        partial = {g.get("partial") for t in page_data()["tabs"] for g in t["groups"] if g.get("partial")}
        end = (pd.Period(min(partial), "M") - 1).strftime("%Y-%m")
    return [p.strftime("%Y-%m") for p in pd.period_range(end=end, periods=12, freq="M")]


def grid(frame, delta: bool) -> np.ndarray:
    f = np.asarray(frame, dtype=np.int64)
    a = np.zeros(NC, np.int64)
    if f.size:
        np.add.at(a, np.cumsum(f[0::2]) if delta else f[0::2], f[1::2])
    return a


def monthly_days(key: str, months: list) -> np.ndarray:
    """(months, cells) array of days with an acquisition."""
    years, out = {}, []
    for m in months:
        y, mm = m.split("-")
        if y not in years:
            f = DATA_REPO / "archive_density" / key / f"{y}.json"
            years[y] = json.loads(f.read_text()) if f.exists() else {"days": []}
        d = years[y]
        out.append(grid(d["days"][int(mm) - 1] if len(d["days"]) >= int(mm) else [], d.get("delta", False)))
    return np.array(out)


def gini(x) -> float:
    x = np.sort(np.asarray(x, float))
    n = len(x)
    return float((2 * np.arange(1, n + 1) - n - 1).dot(x) / (n * x.sum())) if x.sum() > 0 else np.nan


def lorenz_top(x):
    """Cumulative share of days against cumulative share of cells, cells ranked from most to least imaged."""
    y = np.concatenate([[0], np.cumsum(np.sort(np.asarray(x, float))[::-1])])
    y /= y[-1]
    return np.linspace(0, 1, len(y)), y


def land_mask(landsat_monthly: np.ndarray) -> np.ndarray:
    """Land cells: between 60S and 75N, imaged by Landsat 8/9 in at least 6 of the 12 months."""
    lat = 90 - (np.arange(NC) // NCOL + 0.5) * 0.5
    return ((landsat_monthly > 0).sum(0) >= 6) & (lat > -60) & (lat < 75)


def statistics(months: list, land: np.ndarray | None = None):
    """Per-constellation statistics over `months`. Returns the table, each constellation's days per land cell (in cell
    order) and the land mask; pass `land` to use a fixed mask (e.g. the same cells for every year)."""
    C = constellations()
    C = C[[(DATA_REPO / "archive_density" / k).exists() for k in C.key]]
    monthly = {k: monthly_days(k, months) for k in C.key}
    if land is None:
        land = land_mask(monthly[LANDSAT])
    rows, days = [], {}
    for c in C.itertuples():
        m = monthly[c.key]
        d = m.sum(0)[land]
        if d.sum() == 0:
            continue
        days[c.name] = d
        cx, cy = lorenz_top(d)
        active = np.flatnonzero(m.sum(1) > 0)
        rows.append(dict(key=c.key, name=c.name, owner=c.owner, sector=c.sector, first_month=months[active[0]],
                         gini_all=gini(d), gini_imaged=gini(d[d > 0]), reach_pct=100 * np.mean(d > 0),
                         median_days_imaged=float(np.median(d[d > 0])), mean_days=float(d.mean()),
                         top10_share=float(np.interp(0.10, cx, cy))))
    return pd.DataFrame(rows).sort_values("gini_all").reset_index(drop=True), days, land


def fig_gini(S: pd.DataFrame, path: Path) -> None:
    P = S.sort_values("gini_all", ascending=False).reset_index(drop=True)
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(7.2, 4.1), sharey=True,
                                 gridspec_kw=dict(width_ratios=[1.6, 1], wspace=0.08))
    for i, r in P.iterrows():
        c, mk = (CIV if r.sector == "Civil" else COM), MARKER[r.sector]
        a1.plot([r.gini_imaged, r.gini_all], [i, i], color="#BBBBBB", lw=1, zorder=1)
        a1.scatter(r.gini_all, i, s=34, marker=mk, color=c, zorder=3)
        a1.scatter(r.gini_imaged, i, s=34, marker=mk, facecolor="white", edgecolor=c, lw=1.2, zorder=4)
        a2.hlines(i, 0, r.reach_pct, color=c, lw=1.6)
        a2.scatter(r.reach_pct, i, s=30, marker=mk, color=c, zorder=3)
    for a in (a1, a2):
        a.axhline((P.sector == "Commercial").sum() - 0.5, color="#888888", lw=0.6, ls=(0, (2, 2)))
    a1.set_yticks(range(len(P)), P.name)
    a1.set_xlim(0, 1.03)
    a1.set_xlabel("Gini coefficient of imaging days across land cells\n(0 = every cell imaged equally, 1 = all days in one cell)")
    a2.set_xlim(0, 105)
    a2.set_xlabel("Land cells imaged at least once (%)")
    a1.set_ylim(-0.7, len(P) - 0.3)
    a1.set_title("Civil imaging days are spread most evenly")
    a2.set_title("Civil missions reach nearly all land")
    h = [Line2D([], [], marker=MARKER["Civil"], ls="", color=CIV, label="Civil"),
         Line2D([], [], marker=MARKER["Commercial"], ls="", color=COM, label="Commercial"),
         Line2D([], [], marker="o", ls="", color="#444444", label="Gini over all land cells"),
         Line2D([], [], marker="o", ls="", markerfacecolor="white", markeredgecolor="#444444",
                label="Gini over imaged cells only")]
    fig.legend(handles=h, loc="lower center", ncol=4, bbox_to_anchor=(0.5, -0.1), handletextpad=0.3, columnspacing=1.4)
    for a, letter, dx in ((a1, "a", -0.42), (a2, "b", -0.08)):
        a.text(dx, 1.03, letter, transform=a.transAxes, fontsize=10, fontweight="bold", va="bottom")
    fig.savefig(path)
    plt.close(fig)


def fig_lorenz(S: pd.DataFrame, days: dict, path: Path) -> None:
    order = list(S[S.sector == "Civil"].itertuples()) + list(S[S.sector == "Commercial"].itertuples())
    slots = [(r, 0) for r in range(2)] + [(r, c) for r in range(3) for c in range(2, 7)]
    occupied = set(slots[:len(order)])
    lx, ly = lorenz_top(days[LABELS[LANDSAT]])
    fig = plt.figure(figsize=(7.2, 4.7))
    gs = GridSpec(3, 7, figure=fig, width_ratios=[1, 0.3, 1, 1, 1, 1, 1], wspace=0.22, hspace=0.42)
    axes = {}
    for (rr, cc), r in zip(slots, order):
        ax = axes[(rr, cc)] = fig.add_subplot(gs[rr, cc])
        col = CIV if r.sector == "Civil" else COM
        cx, cy = lorenz_top(days[r.name])
        ax.plot([0, 1], [0, 1], color="#999999", lw=0.7, ls=(0, (3, 2)))
        if r.sector == "Commercial":
            ax.plot(lx, ly, color="#9E9E9E", lw=0.9)
        ax.fill_between(cx, cx, cy, color=col, alpha=0.18, lw=0)
        ax.plot(cx, cy, color=col, lw=1.6)
        ax.set_xlim(0, 1); ax.set_ylim(0, 1.02); ax.set_aspect("equal", adjustable="box")
        ax.set_xticks([0, 0.5, 1], ["0", "50", "100"]); ax.set_yticks([0, 0.5, 1], ["0", "50", "100"])
        ax.set_title(SHORT.get(r.name, r.name), fontsize=8, pad=3)
        ax.text(0.96, 0.05, f"G {r.gini_all:.2f}", transform=ax.transAxes, ha="right", va="bottom", fontsize=8, color="#222222")
        ax.tick_params(labelbottom=(rr + 1, cc) not in occupied, labelleft=cc in (0, 2))
    top = axes[(0, 2)].get_position().y1 + 0.045
    fig.text(axes[(0, 0)].get_position().x0, top, "Civil", fontsize=9, fontweight="bold", color=CIV)
    fig.text(axes[(0, 2)].get_position().x0, top, "Commercial", fontsize=9, fontweight="bold", color=COM)
    fig.text(axes[(0, 6)].get_position().x1, top, "grey line: Landsat 8/9, for reference", fontsize=7, color="#555555", ha="right")
    fig.supxlabel("Share of land cells, ranked from most to least imaged (%)", fontsize=9, y=0.03)
    fig.supylabel("Share of all imaging days (%)", fontsize=9, x=0.035)
    fig.savefig(path)
    plt.close(fig)


def fig_lorenz_explainer(path: Path) -> None:
    """How to read the Lorenz curves: two made-up constellations over 1,000 land cells, with numbered notes beside the plot."""
    import textwrap
    n = 1000
    i = np.arange(n)
    mapper = 120 - 90 * (i / n) ** 0.7                        # a systematic mapper: every cell, some more than others
    reach = 0.4
    m = int(reach * n)
    tasked = np.where(i < m, 1 + 60 * (1 - i / m) ** 2, 0.0)   # a tasked imager: 40% of cells, a few of them very often
    mx, my = lorenz_top(mapper)
    tx, ty = lorenz_top(tasked)
    g_map, g_task = gini(mapper), gini(tasked)
    t10_map, t10_task = np.interp(0.10, mx, my), np.interp(0.10, tx, ty)
    ink, note = "#222222", "#555555"

    fig = plt.figure(figsize=(7.2, 4.0))
    gs = GridSpec(1, 2, figure=fig, width_ratios=[1, 1.05], wspace=0.16)
    ax, tx_ax = fig.add_subplot(gs[0]), fig.add_subplot(gs[1])
    ax.plot([0, 1], [0, 1], color="#999999", lw=0.9, ls=(0, (3, 2)), label="Perfectly even, Gini 0")
    ax.fill_between(tx, tx, ty, color=COM, alpha=0.16, lw=0)
    ax.plot(mx, my, color=CIV, lw=2, label=f"Systematic mapper, Gini {g_map:.2f}")
    ax.plot(tx, ty, color=COM, lw=2, label=f"Tasked imager, Gini {g_task:.2f}")
    ax.axvline(0.10, color="#999999", lw=0.7, ls=":")
    for x, y, c in ((0.10, t10_map, CIV), (0.10, t10_task, COM), (reach, 1, COM)):
        ax.plot(x, y, "o", ms=5, color=c, mec="white", mew=0.8, zorder=5)
    ax.set_xlim(0, 1); ax.set_ylim(0, 1.02); ax.set_aspect("equal", adjustable="box")
    ticks = [0, 0.1, 0.25, 0.5, 0.75, 1]
    ax.set_xticks(ticks, [f"{t:.0%}" for t in ticks]); ax.set_yticks(ticks, [f"{t:.0%}" for t in ticks])
    ax.set_xlabel("Share of land cells, ranked from most to least imaged")
    ax.set_ylabel("Share of all imaging days")
    ax.set_title("How to read a Lorenz curve")
    ax.legend(loc="lower right", fontsize=7, handlelength=1.8, borderaxespad=0.3)

    badge = dict(boxstyle="circle,pad=0.25", fc=ink, ec="none")
    spots = {1: (0.72, 0.64), 2: (0.15, 0.36), 3: (0.47, 0.93), 4: (0.27, 0.72)}
    for k, (x, y) in spots.items():
        ax.text(x, y, str(k), ha="center", va="center", fontsize=7, color="white", fontweight="bold", bbox=badge, zorder=6)

    notes = [
        "Each curve ranks the land cells from most to least imaged (left to right) and adds up their imaging days. "
        "A curve on the diagonal means every cell was imaged equally often.",
        f"Read up from 10%: the busiest tenth of land cells holds {t10_task:.0%} of the tasked imager's days, "
        f"but only {t10_map:.0%} of the mapper's (top10_share in the table).",
        f"Where a curve reaches 100% and goes flat, the cells to its right were never imaged: "
        f"the tasked imager reached {reach:.0%} of land cells (reach).",
        "The shaded gap between a curve and the diagonal is half its Gini: the more a curve bows up and to the left, "
        "the more its imaging is concentrated on a few places.",
    ]
    tx_ax.axis("off")
    tx_ax.text(0, 1.0, "Two made-up constellations, 1,000 land cells. In the real panels each curve is\n"
               "one constellation over 12 months; the grey line there is Landsat 8/9, for reference.",
               fontsize=7.5, color=note, style="italic", va="top", linespacing=1.3)
    y = 0.85
    for k, t in enumerate(notes, 1):
        tx_ax.text(0.02, y, str(k), ha="center", va="top", fontsize=7, color="white", fontweight="bold", bbox=badge)
        lines = textwrap.fill(t, 52)
        tx_ax.text(0.08, y + 0.012, lines, fontsize=8, color=ink, va="top", linespacing=1.3)
        y -= 0.047 * (lines.count("\n") + 1) + 0.05
    fig.savefig(path)
    plt.close(fig)


MAP_TOP, MAP_BOTTOM = 84, -62   # latitudes the density page shows
MAP_LAYOUT = [   # rows of the month-map figure: data keys (the legend runs along the bottom)
    ["landsat-landsat-8-and-9", "sentinel2-sentinel-2", "hydrosat-vanzyl", "kuva-hyperfield"],
    ["planet-superdove", "planet-pelican", "planet-tanager", "planet-skysat"],
    ["airbus-pleiades", "airbus-pleiades-neo", "airbus-spot-6-7", "satellogic-aleph-1"],
    ["vantor-legion", "vantor-worldview-2", "vantor-worldview-3", "vantor-geoeye-1"],
]
PAGE_MUTED = "#52514e"
# land and water for the printed maps: further apart than on the page (#e9e8e2 on #f3f2ee), neutral so no data color is mistaken
MAP_LAND, MAP_WATER, MAP_COAST, MAP_FRAME = "#cfcdc4", "#ffffff", "#a9a79e", "#bdbbb3"


def day_steps(max_days: int = 31) -> list:
    """The density page's six map steps for days in a month (its shared scale, 1 to 31): (first, last) day of each."""
    step = lambda v: min(5, int(np.floor(np.log(v) / np.log(max_days + 1) * 6)))
    out = {}
    for v in range(1, max_days + 1):
        out.setdefault(step(v), [v, v])[1] = v
    return [tuple(out[k]) for k in range(6)]


def land_polygons() -> list:
    """The density page's land outline as (lon, lat) arrays (its path is x = lon + 180, y = 90 - lat)."""
    polys = []
    for part in page_data()["land"].split("M")[1:]:
        xy = np.array([p.split(",") for p in part.replace("Z", "").split()], float)
        polys.append(np.column_stack([xy[:, 0] - 180, 90 - xy[:, 1]]))
    return polys


def satellite_counts(group: dict, month: str) -> tuple:
    """Satellites that collected in `month`, and in the group's whole archive on the page: from each month's sensor counts
    (fetched constellations) or satellite list (Landsat, Sentinel-2, SuperDove)."""
    ids = lambda m: set(m.get("sats") or []) | {k for k, v in (m.get("sensors") or {}).items() if v}
    in_month = next((ids(m) for m in group["totals"] if m["month"] == month), set())
    return len(in_month), len(set().union(*(ids(m) for m in group["totals"])))


def fig_month_maps(month: str, path: Path, land: np.ndarray | None = None) -> None:
    """One map per constellation on the density page: days with an acquisition in each 0.5-degree cell in `month`,
    in the page's company colors and its shared monthly scale (the same steps in every panel). Vendors in LEFT_OUT,
    retired constellations (QuickBird, IKONOS, Dove-R, Dove-Classic), vendors still pending and any constellation not on the
    page yet are left out; an empty slot stays blank. With `land` (a land-cell mask, e.g. from statistics()), each panel also
    gives the share of land cells imaged. A box in each panel counts the satellites that collected in the month and those in
    the whole archive on the page (satellite or sensor IDs in the page's monthly totals)."""
    from matplotlib.collections import PolyCollection
    from matplotlib.colors import to_rgb
    tabs = {g["key"]: (t, g) for t in page_data()["tabs"] if not t.get("pending") for g in t["groups"] if g.get("key")}
    steps = day_steps()
    r0, r1 = int((90 - MAP_TOP) / 0.5), int((90 - MAP_BOTTOM) / 0.5)
    ext = (-180, 180, MAP_BOTTOM, MAP_TOP)
    shapes = land_polygons()
    title_month = pd.Period(month, "M").strftime("%B %Y")

    nrow, ncol = len(MAP_LAYOUT), len(MAP_LAYOUT[0])
    width, head, foot, gap_w, gap_h = 7.4, 0.78, 0.72, 0.05, 0.34   # inches, except gap_w (a fraction of a panel's width)
    pw = 0.98 * width / (ncol + (ncol - 1) * gap_w)            # each panel exactly the page map's shape
    ph = pw * (MAP_TOP - MAP_BOTTOM) / 360
    height = head + nrow * ph + (nrow - 1) * gap_h + foot
    fig = plt.figure(figsize=(width, height))
    gs = GridSpec(nrow, ncol, figure=fig, wspace=gap_w, hspace=gap_h / ph, left=0.01, right=0.99,
                  top=1 - head / height, bottom=foot / height)
    fig.suptitle(f"Days with an acquisition in {title_month}, by constellation", x=0.01, y=1 - 0.06 / height,
                 ha="left", va="top", fontsize=10, fontweight="bold")
    fig.text(0.01, 1 - 0.30 / height, "Each 0.5° cell, by how many days of the month it was imaged: one scale for "
             "every panel, in each company's colors from the archive density page.", fontsize=7.2, color=PAGE_MUTED,
             va="top")
    legend_vendors = []
    for i, row in enumerate(MAP_LAYOUT):
        for j, key in enumerate(row):
            ax = fig.add_subplot(gs[i, j])
            ax.set_xticks([]); ax.set_yticks([])
            for s in ax.spines.values():
                s.set_visible(False)
            if key not in tabs or tabs[key][0]["vendor"] in LEFT_OUT or not tabs[key][1].get("has_days"):
                continue
            t, g = tabs[key]
            ramp = np.array([to_rgb(c) for c in t["palette"]["map_light"]])
            if t["vendor"] not in [v for v, _ in legend_vendors]:
                legend_vendors.append((t["vendor"], ramp))
            d = monthly_days(key, [month])[0]
            rgba = np.zeros((NROW, NCOL, 4))
            img = d.reshape(NROW, NCOL)
            idx = np.minimum(5, np.floor(np.log(np.maximum(img, 1)) / np.log(32) * 6)).astype(int)
            rgba[..., :3] = ramp[idx]
            rgba[..., 3] = img > 0
            ax.set_facecolor(MAP_WATER)
            ax.add_collection(PolyCollection(shapes, facecolor=MAP_LAND, edgecolor=MAP_COAST, linewidth=0.15))
            for sp in ax.spines.values():
                sp.set_visible(True); sp.set_color(MAP_FRAME); sp.set_linewidth(0.4)
            ax.imshow(rgba[r0:r1], extent=ext, interpolation="nearest", aspect="auto", zorder=2)
            ax.set_xlim(-180, 180); ax.set_ylim(MAP_BOTTOM, MAP_TOP)
            name = LABELS.get(key, g["constellation"])
            note = t["vendor"]
            if land is not None:
                note += f" · {100 * np.mean(d[land] > 0):.0f}% of land cells"
            ax.set_title(name, fontsize=8.5, fontweight="bold", loc="left", pad=10)
            n_month, n_ever = satellite_counts(g, month)
            short = pd.Period(month, "M").strftime("%b %Y")
            sat_text = f"{n_month} of {n_ever} satellite{'s' if n_ever != 1 else ''} imaged in {short}"
            ax.text(0.015, 0.035, sat_text, transform=ax.transAxes, fontsize=5.6, color="#0b0b0b", va="bottom", ha="left",
                    zorder=5, bbox=dict(boxstyle="round,pad=0.25", fc="white", ec="#d6d5cf", lw=0.4, alpha=0.92))
            ax.text(0, 1.03, note, transform=ax.transAxes, fontsize=6.8, color=PAGE_MUTED, va="bottom")

    # legend along the bottom: each company's six steps in rows of four, the days they stand for under the last row
    per_row, col_w = 4, 10.5                                   # a company's column: 6 steps, then its name
    nrows_leg = -(-len(legend_vendors) // per_row)
    legend_ax = fig.add_axes([0.01, 0.02 / height, 0.98, (foot - 0.12) / height])
    legend_ax.set_axis_off()
    legend_ax.set_xlim(0, per_row * col_w); legend_ax.set_ylim(nrows_leg + 1.3, -1.2)
    legend_ax.text(0, -0.35, "Days imaged in the month", fontsize=7.5, fontweight="bold", va="bottom")
    for k, (vendor, ramp) in enumerate(legend_vendors):
        x0, y0 = (k % per_row) * col_w, k // per_row
        for s in range(6):
            legend_ax.add_patch(plt.Rectangle((x0 + s + 0.04, y0 + 0.12), 0.92, 0.76, color=ramp[s], lw=0))
        legend_ax.text(x0 + 6.25, y0 + 0.5, vendor, fontsize=6.2, va="center", color=PAGE_MUTED)
    for c in range(min(per_row, len(legend_vendors))):
        for s, edge in enumerate([a for a, _ in steps] + [steps[-1][1]]):   # each step's first day, and the month's last
            legend_ax.text(c * col_w + s, nrows_leg + 0.1, str(edge), fontsize=5.8, ha="center", va="top")
    fig.savefig(path, facecolor="white")
    plt.close(fig)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--end", help="last month of the 12-month window, YYYY-MM (default: latest complete month)")
    ap.add_argument("--maps", nargs="*", default=[], metavar="YYYY-MM", help="also draw the month maps for these months")
    ap.add_argument("--out", default=str(REPO / "docs" / "notes" / "archive_concentration"), help="output folder")
    a = ap.parse_args()
    plt.switch_backend("Agg")   # files only; importing the module (e.g. in a notebook) keeps the inline backend
    months = window(a.end)
    tag = f"{months[0].replace('-', '')}_{months[-1].replace('-', '')}"
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    S, days, land = statistics(months)
    n_land = int(land.sum())
    S.to_csv(out / f"archive_gini_by_constellation_{tag}.csv", index=False)
    plt.rcParams.update(STYLE)
    fig_gini(S, out / f"fig_gini_land_cells_{tag}.png")
    fig_lorenz(S, days, out / f"fig_lorenz_civil_commercial_{tag}.png")
    fig_lorenz_explainer(out / "fig_lorenz_how_to_read.png")
    for m in a.maps:
        fig_month_maps(m, out / f"fig_month_maps_{m.replace('-', '')}.png", land=land)
    print(f"{months[0]} to {months[-1]}, {n_land:,} land cells; wrote {4 + len(a.maps)} files to {out}")
    print(S[["name", "gini_all", "gini_imaged", "reach_pct"]].round(2).to_string(index=False))


if __name__ == "__main__":
    main()
