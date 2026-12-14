"""How evenly each constellation's archive covers land: Gini coefficients and Lorenz curves of imaging days.

Reads the published archive density data (the data repository's archive_density/ folders, and the group metadata
embedded in html/archive_density.html) and writes, for one 12-month window:

    archive_gini_by_constellation_<window>.csv    per-constellation statistics
    fig_gini_land_cells_<window>.png              Gini over all land cells and over imaged cells, with reach
    fig_lorenz_civil_commercial_<window>.png      Lorenz curves, civil and commercial small multiples
    fig_lorenz_how_to_read.png                    how to read a Lorenz curve, on made-up constellations

Method
- A cell's value is its number of days with at least one acquisition, summed over the 12 months ("days" frames).
- Constellations: every one on the density page with day counts, except Kuva (its full archive is not visible yet) and
  any with no acquisition on land in the window (IKONOS, QuickBird). Civil = USGS / NASA and ESA.
- Land cells: 0.5-degree cells between 60S and 75N that Landsat 8/9 imaged in at least 6 of the 12 months.
- Gini over all land cells counts never-imaged cells as 0; "imaged cells only" drops them. It measures evenness across
  space: each cell's days are totalled over the window, so when in the year a cell was imaged does not enter.
- Lorenz curves rank cells from most to least imaged; the shaded gap from the diagonal is half the Gini.
- Cloud cover is not considered.

    python lib/archive_concentration.py                     # latest 12 complete months
    python lib/archive_concentration.py --end 2026-11 --out docs/notes/archive_concentration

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
LEFT_OUT = {"Kuva Space"}          # full archive not visible yet

LABELS = {   # data key: label used in tables and figures (a constellation not listed keeps the page's name)
    "landsat-landsat-8-and-9": "Landsat 8/9", "sentinel2-sentinel-2": "Sentinel-2",
    "planet-superdove": "SuperDove", "planet-pelican": "Pelican", "planet-tanager": "Tanager",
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


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--end", help="last month of the 12-month window, YYYY-MM (default: latest complete month)")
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
    print(f"{months[0]} to {months[-1]}, {n_land:,} land cells; wrote 4 files to {out}")
    print(S[["name", "gini_all", "gini_imaged", "reach_pct"]].round(2).to_string(index=False))


if __name__ == "__main__":
    main()
