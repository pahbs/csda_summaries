"""Revisit from tracked orbits: each constellation's real satellites, from CelesTrak's orbital elements (GP data),
propagated with SGP4, instead of one idealized circular orbit per sensor.

The approach (CelesTrak GP JSON -> sgp4) follows the CSDA Vendor Orbit Visualization tool (NASA, B. Osmanoglu,
2026-12-15). Which satellites belong to which dashboard constellation is set in specs/orbit_manifest.csv.

CelesTrak's data is fetched on demand and cached outside the repository (its usage policy: don't redistribute,
don't fetch more often than needed). Only derived values (counts, altitudes, inclinations, revisit) are written out.

    gp = orbits.fetch_gp()                       # cached copy of CelesTrak's active group (<= 1 day old)
    sats = orbits.resolve(gp)                    # {group: [GP record, ...]} from the manifest
    p = orbits.tracked_passes(sats['Legion'])    # every pass of those satellites over the revisit sites
"""
import json
import re
import time
import urllib.request
import warnings
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

R_EARTH, OMEGA_EARTH = 6378.137, 7.2921159e-5
CACHE = Path("/explore/nobackup/people/pmontesa/orbits")
MANIFEST = Path(__file__).resolve().parents[1] / "specs" / "orbit_manifest.csv"
GP_URL = "https://celestrak.org/NORAD/elements/gp.php?{q}&FORMAT=JSON"
AGENT = "csda-summaries-revisit/1.0"


def _get(q: str):
    req = urllib.request.Request(GP_URL.format(q=q), headers={"User-Agent": AGENT})
    with urllib.request.urlopen(req, timeout=90) as r:
        txt = r.read().decode()
    try:
        return json.loads(txt)
    except ValueError:                                   # 'No GP data found'
        return []


def fetch_gp(cache: Path = CACHE, max_age_h: float = 24) -> List[dict]:
    """CelesTrak's active group as GP records, from the newest cached copy if it is under max_age_h old."""
    cache.mkdir(parents=True, exist_ok=True)
    old = sorted(cache.glob("gp_active_*.json"), key=lambda p: p.stat().st_mtime)
    if old and time.time() - old[-1].stat().st_mtime < max_age_h * 3600:
        return json.loads(old[-1].read_text())
    d = _get("GROUP=active")
    (cache / f"gp_active_{pd.Timestamp.utcnow():%Y-%m-%d}.json").write_text(json.dumps(d))
    return d


def _by_catnr(catnr: int, cache: Path = CACHE, max_age_h: float = 24) -> Optional[dict]:
    fn = cache / f"gp_catnr_{catnr}.json"
    if fn.exists() and time.time() - fn.stat().st_mtime < max_age_h * 3600:
        d = json.loads(fn.read_text())
    else:
        d = _get(f"CATNR={catnr}")
        fn.write_text(json.dumps(d))
    return d[0] if d else None


def load_manifest(path: Path = MANIFEST) -> pd.DataFrame:
    return pd.read_csv(path, dtype=str, keep_default_na=False)


def resolve(gp: List[dict], manifest: Optional[pd.DataFrame] = None) -> Dict[str, List[dict]]:
    """{group: [GP record, ...]}: the satellites matching each manifest row (name pattern, launch-year range from the
    COSPAR ID, and NORAD IDs listed in `catnr`). Groups with no match map to []."""
    m = load_manifest() if manifest is None else manifest
    out = {}
    for r in m.itertuples():
        recs = []
        if r.match:
            pat = re.compile(r.match)
            y0, y1 = int(r.cospar_from or 0), int(r.cospar_to or 9999)
            recs = [x for x in gp if pat.search(x["OBJECT_NAME"]) and y0 <= int(x["OBJECT_ID"][:4]) <= y1]
        for c in filter(None, r.catnr.split(";")):
            if not any(int(x["NORAD_CAT_ID"]) == int(c) for x in recs):
                rec = _by_catnr(int(c))
                if rec:
                    recs.append(rec)
        out[r.group] = sorted(recs, key=lambda x: x["OBJECT_NAME"])
    return out


def mean_altitude_km(rec: dict) -> float:
    n = rec["MEAN_MOTION"] * 2 * np.pi / 86400
    return float((398600.4418 / n ** 2) ** (1 / 3) - R_EARTH)


def _satrec(rec: dict):
    from sgp4.api import Satrec
    from sgp4 import omm
    s = Satrec()
    omm.initialize(s, {k: str(v) for k, v in rec.items()})
    return s


def _sun(d):
    """Low-precision solar ecliptic longitude and obliquity (rad) at d days since J2000."""
    g = np.radians(357.528 + 0.9856003 * d)
    lam = np.radians(280.460 + 0.9856474 * d) + np.radians(1.915) * np.sin(g) + np.radians(0.020) * np.sin(2 * g)
    return lam, np.radians(23.439 - 4e-7 * d)


def tracked_passes(recs: List[dict], lats=(0, 40, 60), n_lon: int = 36, days: int = 365, step_s: float = 120,
                   start: Optional[str] = None) -> dict:
    """Every pass of the satellites `recs` over sites at `lats` x `n_lon` longitudes for `days` days from `start`
    (default: the newest element epoch, so propagation runs forward from the data). Arrays: sat (index into recs),
    lat (index into lats), lon (index), t (days from start), doy (day of year), off_nadir (deg, at closest approach)
    and sun (sun elevation at the site, deg). A pass is the moment the site crosses the satellite's orbit-normal plane
    (closest approach), as in vendor_specs.orbit_passes, with the orbit plane, argument of latitude and radius taken
    from the SGP4 state at every step. Satellites SGP4 cannot propagate (e.g. decayed) are skipped; `failed` lists them."""
    from sgp4.api import SatrecArray
    t0 = pd.Timestamp(start) if start else max(pd.Timestamp(r["EPOCH"]) for r in recs)
    t = np.arange(0, days * 86400, step_s)
    j2000 = pd.Timestamp("2000-01-01 12:00")
    d = (t0 - j2000).total_seconds() / 86400 + t / 86400               # days since J2000 (UT ~ UTC)
    jd, fr = np.full(len(t), 2451545.0), d
    gmst = np.radians(280.46061837 + 360.98564736629 * d)
    lam, eps = _sun(d)
    sunv = np.stack([np.cos(lam), np.cos(eps) * np.sin(lam), np.sin(eps) * np.sin(lam)])   # equatorial, unit
    doy0 = t0.dayofyear + (t0 - t0.normalize()).total_seconds() / 86400
    year_days = 366 if t0.is_leap_year else 365
    out = {k: [] for k in ("sat", "lat", "lon", "t", "off_nadir", "sun")}
    failed = []
    for si, rec in enumerate(recs):
        e, r, v = SatrecArray([_satrec(rec)]).sgp4(jd, fr)
        e, r, v = e[0], r[0], v[0]
        good = e == 0
        if good.mean() < 0.5:
            failed.append(rec["OBJECT_NAME"])
            continue
        h = np.cross(r, v)
        hn = np.linalg.norm(h, axis=1)
        inc = np.arccos(np.clip(h[:, 2] / hn, -1, 1))
        raan = np.arctan2(h[:, 0], -h[:, 1])
        rn = np.linalg.norm(r, axis=1)
        u = np.arctan2(r[:, 2] / np.sin(inc), r[:, 0] * np.cos(raan) + r[:, 1] * np.sin(raan))
        si_, ci_ = np.sin(inc), np.cos(inc)
        horizon = np.arccos(np.clip(R_EARTH / rn, -1, 1))
        for li, lat in enumerate(lats):
            cp, sp = np.cos(np.radians(lat)), np.sin(np.radians(lat))
            for lo, lon in enumerate(np.linspace(0, 2 * np.pi, n_lon, endpoint=False)):
                psi = lon + gmst - raan
                x, y = cp * np.cos(psi), ci_ * cp * np.sin(psi) + sp * si_
                cross = np.arcsin(np.clip(-si_ * cp * np.sin(psi) + sp * ci_, -1, 1))
                dl = np.angle(np.exp(1j * (u - np.arctan2(y, x))))
                k = np.flatnonzero((dl[:-1] < 0) & (dl[1:] >= 0) & (dl[:-1] > -0.5) & good[:-1] & good[1:])
                f = dl[k] / (dl[k] - dl[k + 1])
                c = np.abs(cross[k] + f * (cross[k + 1] - cross[k]))
                rk = rn[k] + f * (rn[k + 1] - rn[k])
                ok = c < horizon[k]
                k, f, c, rk = k[ok], f[ok], c[ok], rk[ok]
                tk = t[k] + f * step_s
                ang = lon + gmst[k] + OMEGA_EARTH * f * step_s
                s = sunv[:, k]
                p = np.stack([cp * np.cos(ang), cp * np.sin(ang), np.full_like(ang, sp)])
                out["sat"].append(np.full(len(tk), si))
                out["lat"].append(np.full(len(tk), li))
                out["lon"].append(np.full(len(tk), lo))
                out["t"].append(tk / 86400)
                out["off_nadir"].append(np.degrees(np.arctan2(np.sin(c), rk / R_EARTH - np.cos(c))))
                out["sun"].append(np.degrees(np.arcsin(np.clip((s * p).sum(0), -1, 1))))
    res = {k: (np.concatenate(v) if v else np.array([])) for k, v in out.items()}
    res["doy"] = (doy0 + res["t"] - 1) % year_days + 1
    res.update(lats=tuple(lats), n_lon=n_lon, days=days, start=str(t0), failed=failed,
               names=[x["OBJECT_NAME"] for x in recs])
    return res


def gap_stats(p: dict, ok: np.ndarray, li: int, d0: float, d1: float) -> dict:
    """Mean revisit (days) and the gaps between successive qualifying passes at latitude index li, within days of
    year d0..d1 (inclusive), over all longitudes: median, 90th percentile and longest gap (days)."""
    sel = ok & (p["lat"] == li) & (p["doy"] >= d0) & (p["doy"] < d1 + 1)
    n_days = d1 - d0 + 1
    rate = sel.sum() / (p["n_lon"] * n_days)
    gaps = []
    for lo in range(p["n_lon"]):
        tt = np.sort(p["t"][sel & (p["lon"] == lo)])
        if len(tt) > 1:
            g = np.diff(tt)
            gaps.append(g[g < n_days])                  # gaps inside the window, not across the year end
    g = np.concatenate(gaps) if gaps else np.array([])
    return dict(mean=1 / rate if rate > 0 else np.inf,
                median=float(np.median(g)) if len(g) else np.nan,
                p90=float(np.percentile(g, 90)) if len(g) else np.nan,
                longest=float(g.max()) if len(g) else np.nan)


def ltan_hours(rec: dict) -> float:
    """Local time of the ascending node (hours) at the element epoch: RAAN against the sun's right ascension."""
    d = (pd.Timestamp(rec["EPOCH"]) - pd.Timestamp("2000-01-01 12:00")).total_seconds() / 86400
    lam, eps = _sun(d)
    ra_sun = np.degrees(np.arctan2(np.cos(eps) * np.sin(lam), np.cos(lam)))
    return float(((rec["RA_OF_ASC_NODE"] - ra_sun) / 15 + 12) % 24)


MODEL_EPOCH = pd.Timestamp("2026-01-01T00:00:00")   # the page's orbit model counts time from here (D0 in the dashboard)


def model_elements(r: dict, alt_km: float) -> Tuple[float, float]:
    """The satellite's ascending node and argument of latitude (deg) at MODEL_EPOCH for the page's circular-orbit model:
    the element set carried back from its epoch with the same J2 rates the page uses (so the page, carried forward,
    puts the orbit plane where it is at the epoch). Derived, rounded values for drawing, not a precise ephemeris."""
    R, MU_, J2_ = 6378.137, 398600.4418, 1.08263e-3
    a = R + alt_km
    ci = np.cos(np.radians(r["INCLINATION"]))
    n0 = np.sqrt(MU_ / a ** 3)
    n = n0 * (1 + 1.5 * J2_ * (R / a) ** 2 * (4 * ci * ci - 1))
    rate = -1.5 * n0 * J2_ * (R / a) ** 2 * ci
    dt = (pd.Timestamp(r["EPOCH"]).tz_localize(None) - MODEL_EPOCH).total_seconds()
    raan = (r["RA_OF_ASC_NODE"] - np.degrees(rate * dt)) % 360
    u = (r["ARG_OF_PERICENTER"] + r["MEAN_ANOMALY"] - np.degrees(n * dt)) % 360
    return round(float(raan), 2), round(float(u), 2)


def satellite_table(sats: Dict[str, List[dict]]) -> pd.DataFrame:
    """One row per tracked satellite: group, name, NORAD and COSPAR IDs, element epoch, mean altitude (km),
    inclination (deg), local time of the ascending node (h), eccentricity, and the ascending node and argument of
    latitude at MODEL_EPOCH for the page's orbit model (model_elements). Derived values only."""
    rows = []
    for g, recs in sats.items():
        for r in recs:
            alt = round(mean_altitude_km(r), 1)
            raan, u = model_elements(r, alt)
            rows.append(dict(group=g, name=r["OBJECT_NAME"], norad=int(r["NORAD_CAT_ID"]), cospar=r["OBJECT_ID"],
                             epoch=str(r["EPOCH"])[:19], alt_km=alt, incl_deg=round(r["INCLINATION"], 2),
                             ltan_h=round(ltan_hours(r), 2), ecc=round(r["ECCENTRICITY"], 5), raan_model_deg=raan, u_model_deg=u))
    return pd.DataFrame(rows)


def passes_dir(date: str) -> Path:
    return CACHE / "passes" / date


def save_passes(sats: Dict[str, List[dict]], date: str, **kw) -> Path:
    """Compute tracked_passes for every group with satellites and save one .npz per group (skips ones already saved)."""
    out = passes_dir(date)
    out.mkdir(parents=True, exist_ok=True)
    for g, recs in sats.items():
        fn = out / (re.sub(r"[^A-Za-z0-9]+", "_", g) + ".npz")
        if not recs or fn.exists():
            continue
        t0 = time.time()
        p = tracked_passes(recs, **kw)
        arrays = {k: v for k, v in p.items() if isinstance(v, np.ndarray)}
        meta = {k: v for k, v in p.items() if not isinstance(v, np.ndarray)}
        np.savez_compressed(fn, meta=json.dumps(dict(meta, group=g)), **arrays)
        print(f"{g}: {len(recs)} satellites, {len(p['t'])} passes, {round(time.time() - t0)} s"
              + (f", failed {p['failed']}" if p["failed"] else ""), flush=True)
    return out


def load_passes(date: str) -> Dict[str, dict]:
    """{group: passes} from save_passes."""
    res = {}
    for fn in sorted(passes_dir(date).glob("*.npz")):
        z = np.load(fn)
        meta = json.loads(str(z["meta"]))
        p = {k: z[k] for k in z.files if k != "meta"}
        p.update(meta)
        p["lats"] = tuple(p["lats"])
        res[meta["group"]] = p
    return res


def latest_passes_date() -> Optional[str]:
    """The newest date with saved passes (CACHE/passes/YYYY-MM-DD), None if there are none."""
    ds = sorted(d.name for d in (CACHE / "passes").glob("????-??-??") if any(d.glob("*.npz")))
    return ds[-1] if ds else None


def load_tracked(date: str, table: Optional[pd.DataFrame] = None) -> Dict[str, dict]:
    """load_passes, with each group's mean altitude (km) and satellite list (from tracked_satellites.csv) attached."""
    res = load_passes(date)
    table = pd.read_csv(MANIFEST.with_name("tracked_satellites.csv")) if table is None else table
    for g, p in res.items():
        t = table[(table.group == g) & ~table.name.isin(p["failed"])]      # not the ones SGP4 could not carry a year
        p["alt_km"] = float(t.alt_km.mean()) if len(t) else np.nan
        p["satellites"] = t.drop(columns="group").to_dict("records")
        p["elements_date"] = date
    return res


# --------------------------------------------------------------------------
# Fleet: how many were launched, are in orbit, and acquired images in recent months
# --------------------------------------------------------------------------
STORE = Path("/explore/nobackup/people/pmontesa/multistac/global_analysis/monthly_fp")   # archive_density.py's store


def fetch_satcat(cache: Path = CACHE, max_age_h: float = 72) -> pd.DataFrame:
    """CelesTrak's full satellite catalog (every object ever cataloged, with launch and decay dates and status)."""
    old = sorted(cache.glob("satcat_*.csv"), key=lambda p: p.stat().st_mtime)
    if not old or time.time() - old[-1].stat().st_mtime > max_age_h * 3600:
        req = urllib.request.Request("https://celestrak.org/pub/satcat.csv", headers={"User-Agent": AGENT})
        fn = cache / f"satcat_{pd.Timestamp.utcnow():%Y-%m-%d}.csv"
        with urllib.request.urlopen(req, timeout=300) as r:
            fn.write_bytes(r.read())
        old = [fn]
    return pd.read_csv(old[-1], dtype=str, keep_default_na=False)


def fleet_counts(satcat: pd.DataFrame, manifest: Optional[pd.DataFrame] = None) -> Dict[str, dict]:
    """{group: launched, in_orbit, operational}: payloads matching the manifest row in CelesTrak's catalog (launch_match,
    else match; COSPAR launch years; NORAD IDs in catnr). in_orbit = no decay date; operational = CelesTrak's status
    operational, partly operational, backup, spare or extended."""
    m = load_manifest() if manifest is None else manifest
    pay = satcat[satcat.OBJECT_TYPE == "PAY"]
    out = {}
    for r in m.itertuples():
        pat = r.launch_match or r.match
        sel = pd.Series(False, index=pay.index)
        if pat:
            y = pay.OBJECT_ID.str[:4].astype(int)
            with warnings.catch_warnings():                  # patterns with groups: only matching is wanted
                warnings.simplefilter("ignore", UserWarning)
                sel = pay.OBJECT_NAME.str.contains(pat, regex=True) & (y >= int(r.cospar_from or 0)) & (y <= int(r.cospar_to or 9999))
        sel |= pay.NORAD_CAT_ID.isin([c for c in r.catnr.split(";") if c])
        s = pay[sel]
        if r.group in ("EMIT", "ECOSTRESS"):                  # instruments on the ISS: one platform
            s = s.head(1)
        out[r.group] = dict(launched=int(len(s)), in_orbit=int((s.DECAY_DATE == "").sum()),
                            operational=int(s.OPS_STATUS_CODE.isin(list("+PBSX")).sum()))
    return out


# Catalog satellite IDs (archive_density.py's store) -> CelesTrak names. A function maps an ID to a name; None = count only
# (Planet's IDs for Doves, Pelicans and Tanagers are hardware numbers with no published link to the catalog names).
ACTIVITY = {
    "Pleiades":   ("airbus", lambda i: {"PHR1A": "PLEIADES 1A", "PHR1B": "PLEIADES 1B"}.get(i)),
    "PleiadesNeo": ("airbus", lambda i: f"PLEIADES NEO {i[4:]}" if i.startswith("PNEO") else None),
    "SPOT-6/7":   ("airbus", lambda i: f"SPOT {i[4:]}" if i in ("SPOT6", "SPOT7") else None),
    "Legion":     ("vantor", lambda i: f"LEGION {int(i[2:])}" if i.startswith("LG") else None),
    "WorldView-1": ("worldview", lambda i: "WORLDVIEW-1 (WV-1)" if i == "WV01" else None),
    "WorldView-2": ("worldview", lambda i: "WORLDVIEW-2 (WV-2)" if i == "WV02" else None),
    "WorldView-3": ("worldview", lambda i: "WORLDVIEW-3 (WV-3)" if i == "WV03" else None),
    "GeoEye-1":   ("geoeye", lambda i: "GEOEYE 1" if i == "GE01" else None),
    "SkySat C1":  ("skysat", lambda i: f"SKYSAT-C{int(i[3:])}" if re.fullmatch(r"SSC\d+", i) else None),
    "SkySat A/B": ("skysat", lambda i: {"SSA": "SKYSAT-A", "SSB": "SKYSAT-B"}.get(i)),
    "NewSat Mark V": ("satellogic", lambda i: f"NUSAT-{int(i[2:])}" if re.fullmatch(r"SN\d+", i) else None),
    "NewSat Mark IV": ("satellogic", lambda i: f"NUSAT-{int(i[2:])}" if re.fullmatch(r"SN\d+", i) else None),
    "Kuva":       ("kuva", lambda i: f"HYPERFIELD-{i[3:]}" if i.startswith("HF-") else None),
    "Landsat 8/9": ("landsat", lambda i: f"LANDSAT {i[-1]}" if i.startswith("landsat-") else None),
    "Sentinel-2": ("sentinel2", lambda i: f"SENTINEL-{i[-2:].upper()}" if i.startswith("sentinel-2") else None),
    "PlanetScope SuperDove": ("superdove", None),
    "PlanetScope Dove-Classic/Dove-R": ("doveclassic", None),     # retired 2022: Planet's catalog has none since
    "Pelican Gen 2": ("pelican", None),
    "Tanager":    ("tanager", None),
    "HydroSat":   ("hydrosat", None),
}


def catalog_ids(vendor: str, months: List[str], store: Path = STORE) -> List[str]:
    """Satellite IDs with at least one item in the vendor's catalog in any of `months` (YYYY-MM), from archive_density's store."""
    sj = store / vendor / "satellites.json"
    seen = set()
    if sj.exists():
        stored = json.loads(sj.read_text())["months"]
        for m in months:
            seen |= {k for k, v in stored.get(m, {}).items() if v}
        return sorted(seen)
    for m in months:
        fn = store / vendor / f"{m}.pkl"
        if fn.exists():
            seen |= set(pd.read_pickle(fn).sensor.dropna().astype(str))
    return sorted(seen)


def recent_months(n: int = 3, today: Optional[pd.Timestamp] = None) -> List[str]:
    """The last n full months, oldest first (YYYY-MM)."""
    this = (today or pd.Timestamp.today()).to_period("M")
    return [f"{this - k}" for k in range(n, 0, -1)]


def acquiring(sats: Dict[str, List[dict]], months: List[str], store: Path = STORE) -> Dict[str, dict]:
    """{group: n, ids, names, basis} for groups with a catalog: the satellites with images in any of `months`. names = the
    CelesTrak names they map to (None for count-only catalogs). Groups sharing a catalog get only IDs whose name is
    one of their own satellites (Satellogic Mark IV / V)."""
    out = {}
    for g, (vendor, f) in ACTIVITY.items():
        ids = catalog_ids(vendor, months, store)
        if f is None:
            out[g] = dict(n=len(ids), ids=ids, names=None, basis=f"{vendor} catalog, count only", months=list(months))
            continue
        own = {r["OBJECT_NAME"].split(" (")[0] if not r["OBJECT_NAME"].startswith("WORLDVIEW") else r["OBJECT_NAME"]
               for r in sats.get(g, [])}
        pairs = [(i, f(i)) for i in ids if f(i)]
        if g.startswith("NewSat"):                           # split by the group's own satellites
            pairs = [(i, n) for i, n in pairs if n in own]
        out[g] = dict(n=len(pairs), ids=[i for i, _ in pairs], names=sorted({n for _, n in pairs}),
                      basis=f"{vendor} catalog", months=list(months))
    return out


def restrict(p: dict, keep: List[int]) -> dict:
    """The passes of only the satellites at indices `keep` (into p['names']), renumbered."""
    keep = sorted(keep)
    new = {old: i for i, old in enumerate(keep)}
    m = np.isin(p["sat"], keep)
    q = {k: (v[m] if isinstance(v, np.ndarray) and len(v) == len(p["sat"]) else v) for k, v in p.items()}
    q["sat"] = np.array([new[s] for s in p["sat"][m]], dtype=int)
    q["names"] = [p["names"][i] for i in keep]
    q["failed"] = [n for n in p["failed"] if n in q["names"]]
    return q


def apply_activity(tracked: Dict[str, dict], act: Dict[str, dict], fleet: Dict[str, dict]) -> Dict[str, dict]:
    """Keep only the satellites that acquired images (act), and attach p['fleet'] = launched / in orbit / operational /
    tracked / acquiring for the page. Named catalogs keep those satellites; count-only catalogs keep that many of the
    tracked satellites (a fixed, evenly spread choice); groups with no catalog keep all (acquiring = None).
    Groups in fleet without tracked passes get an entry with only 'fleet'."""
    out = {}
    for g in set(tracked) | set(fleet):
        p, a, f = tracked.get(g), act.get(g), dict(fleet.get(g, {}))
        alive = [i for i, n in enumerate(p["names"]) if n not in p["failed"]] if p else []
        f.update(tracked=len(alive), acquiring=a["n"] if a else None, basis=a["basis"] if a else None,
                 months=a["months"] if a else None, ids=a["ids"] if a else None)
        if p is None:
            out[g] = dict(fleet=f)
            continue
        keep = alive
        if a is not None:
            if a["names"] is not None:
                short = lambda n: n if n.startswith("WORLDVIEW") else n.split(" (")[0]
                keep = [i for i in alive if short(p["names"][i]) in a["names"]]
                f["unmatched"] = sorted(set(a["names"]) - {short(p["names"][i]) for i in alive})
            elif a["n"] < len(alive):
                keep = [alive[int(j)] for j in np.round(np.linspace(0, len(alive) - 1, a["n"])).astype(int)] if a["n"] else []
                f["chosen"] = True
        f["used"] = len(keep)
        q = restrict(p, keep) if keep != alive or p["failed"] else dict(p)
        q["fleet"] = f
        if "satellites" in p:
            names = set(q["names"])
            q["satellites"] = [s for s in p["satellites"] if s["name"] in names]
        out[g] = q
    return out


if __name__ == "__main__":       # python lib/orbits.py [date]: fetch, resolve, propagate and save (heavy: run on a forest node)
    import sys
    gp = fetch_gp()
    sats = resolve(gp)
    date = sys.argv[1] if len(sys.argv) > 1 else f"{pd.Timestamp.utcnow():%Y-%m-%d}"
    tbl = satellite_table(sats)
    tbl.to_csv(MANIFEST.with_name("tracked_satellites.csv"), index=False, lineterminator="\n")
    print(f"{len(tbl)} satellites in {tbl.group.nunique()} groups -> {MANIFEST.with_name('tracked_satellites.csv')}")
    print("saved to", save_passes(sats, date))
