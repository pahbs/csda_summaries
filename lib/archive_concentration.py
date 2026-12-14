"""How evenly each constellation's archive covers land: Gini coefficients and Lorenz curves of imaging days.

Reads the published archive density data (the data repository's archive_density/ folders, and the group metadata
embedded in html/archive_density.html) and writes, for one 12-month window:

    archive_gini_by_constellation_<window>.csv    per-constellation statistics
    fig_gini_land_cells_<window>.png              Gini over all land cells and over imaged cells, with reach
    fig_lorenz_civil_commercial_<window>.png      Lorenz curves, civil and commercial small multiples

Method
- A cell's value is its number of days with at least one acquisition, summed over the 12 months ("days" frames).
- Land cells: 0.5-degree cells between 60S and 75N that Landsat 8/9 imaged in at least 6 of the 12 months.
- Gini over all land cells counts never-imaged cells as 0; "imaged cells only" drops them.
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

import matplotlib
matplotlib.use("Agg")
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
CIV, COM = "#0072B2", "#D55E00"   # Okabe-Ito blue and vermillion

CONSTELLATIONS = {   # data key: label, in the order of the page's tabs
    "landsat-landsat-8-and-9": "Landsat 8/9", "sentinel2-sentinel-2": "Sentinel-2",
    "planet-superdove": "SuperDove", "planet-pelican": "Pelican", "planet-tanager": "Tanager",
    "hydrosat-vanzyl": "Hydrosat VanZyl", "vantor-legion": "Legion", "vantor-worldview-2": "WorldView-2",
    "vantor-worldview-3": "WorldView-3", "vantor-geoeye-1": "GeoEye-1", "airbus-pleiades": "Pléiades",
    "airbus-pleiades-neo": "Pléiades Neo", "airbus-spot-6-7": "SPOT 6/7", "satellogic-aleph-1": "Satellogic Aleph-1",
    "kuva-hyperfield": "Kuva Hyperfield",
}
CIVIL = {"landsat-landsat-8-and-9", "sentinel2-sentinel-2"}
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
            years[y] = json.loads((DATA_REPO / "archive_density" / key / f"{y}.json").read_text())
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


def statistics(months: list):
    have = [k for k in CONSTELLATIONS if (DATA_REPO / "archive_density" / k).exists()]
    monthly = {k: monthly_days(k, months) for k in have}
    lat = 90 - (np.arange(NC) // NCOL + 0.5) * 0.5
    land = ((monthly["landsat-landsat-8-and-9"] > 0).sum(0) >= 6) & (lat > -60) & (lat < 75)
    rows, days = [], {}
    for k in have:
        d = monthly[k].sum(0)[land]
        if d.sum() == 0:
            continue
        days[k] = d
        cx, cy = lorenz_top(d)
        rows.append(dict(key=k, name=CONSTELLATIONS[k], sector="Civil" if k in CIVIL else "Commercial",
                         gini_all=gini(d), gini_imaged=gini(d[d > 0]), reach_pct=100 * np.mean(d > 0),
                         median_days_imaged=float(np.median(d[d > 0])), mean_days=float(d.mean()),
                         top10_share=float(np.interp(0.10, cx, cy))))
    return pd.DataFrame(rows).sort_values("gini_all").reset_index(drop=True), days, int(land.sum())


def fig_gini(S: pd.DataFrame, path: Path) -> None:
    P = S.sort_values("gini_all", ascending=False).reset_index(drop=True)
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(7.2, 4.1), sharey=True,
                                 gridspec_kw=dict(width_ratios=[1.6, 1], wspace=0.08))
    for i, r in P.iterrows():
        c, mk = (CIV, "o") if r.sector == "Civil" else (COM, "s")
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
    h = [Line2D([], [], marker="o", ls="", color=CIV, label="Civil"),
         Line2D([], [], marker="s", ls="", color=COM, label="Commercial"),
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
    lx, ly = lorenz_top(days["landsat-landsat-8-and-9"])
    fig = plt.figure(figsize=(7.2, 4.7))
    gs = GridSpec(3, 7, figure=fig, width_ratios=[1, 0.3, 1, 1, 1, 1, 1], wspace=0.22, hspace=0.42)
    axes = {}
    for (rr, cc), r in zip(slots, order):
        ax = axes[(rr, cc)] = fig.add_subplot(gs[rr, cc])
        col = CIV if r.sector == "Civil" else COM
        cx, cy = lorenz_top(days[r.key])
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


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--end", help="last month of the 12-month window, YYYY-MM (default: latest complete month)")
    ap.add_argument("--out", default=str(REPO / "docs" / "notes" / "archive_concentration"), help="output folder")
    a = ap.parse_args()
    months = window(a.end)
    tag = f"{months[0].replace('-', '')}_{months[-1].replace('-', '')}"
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    S, days, n_land = statistics(months)
    S.to_csv(out / f"archive_gini_by_constellation_{tag}.csv", index=False)
    plt.rcParams.update(STYLE)
    fig_gini(S, out / f"fig_gini_land_cells_{tag}.png")
    fig_lorenz(S, days, out / f"fig_lorenz_civil_commercial_{tag}.png")
    print(f"{months[0]} to {months[-1]}, {n_land:,} land cells; wrote 3 files to {out}")
    print(S[["name", "gini_all", "gini_imaged", "reach_pct"]].round(2).to_string(index=False))


if __name__ == "__main__":
    main()
