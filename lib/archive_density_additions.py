"""Daily additions to the archive density counts: what each run added, split into new acquisitions and backfill.

Run by archive_density_daily.sh after the page is built. For every constellation on the page it compares the monthly
counts with the previous run's and splits the difference:
  new today   acquired after the previous run fetched that store (the newest month file's time), so it could not
              have been counted before
  backfill    acquired earlier but in the vendor's catalog only now (catalog lag; days a failed fetch missed),
              split into the current month and earlier months
SuperDove's new acquisitions come from Planet's stats for the time between the two runs' counts (capped at what the
run added). Stores counted per cell without dates (Landsat, Sentinel-2, Dove-R, Dove-Classic) give the total alone.
SuperDove is counted once a week (archive_density_daily.sh, SUPERDOVE_DAY); on the other days its counts are the stored
ones, so its numbers are left blank and the note says so, and the weekly run compares with the previous weekly count.

History: STORE/additions/additions.csv (one row per constellation and run), copied to the data repository as
archive_density/additions.csv; STORE/additions/state.json holds the counts and fetch times the next run compares with.
While commercial data is withheld, only the public (civil) rows are copied to the data repository.

  python archive_density_additions.py                    after a build (the first run only records a baseline)
  python archive_density_additions.py --previous-page OLD.html --cutoff 2026-12-17T12:02Z [--cutoff superdove=...]
                                                          one-off: compare with an older page and fetch time
"""
import argparse
import json
import re
import sys
from pathlib import Path

import pandas as pd

import archive_density as a
import data_repo

FOLDER = a.STORE / "additions"
STATE, HISTORY = FOLDER / "state.json", FOLDER / "additions.csv"
COLUMNS = ["date", "run", "vendor", "constellation", "unit", "new_today", "backfill_this_month", "backfill_earlier",
           "net_new", "archive_total", "since", "note"]
DATED = {"superdove"}   # cell stores whose new acquisitions Planet's stats can date
UNDATED = {"landsat", "sentinel2", "dover", "doveclassic"}   # cell stores without dates: total added only
WEEKLY = {"superdove": "counted weekly, on Sundays"}   # stores not counted every run: blank numbers on the other days


def page_totals(page: Path) -> dict:
    """{constellation: (vendor, unit, {month: n})} from a built page's embedded data (combined groups left out)."""
    s = page.read_text()
    m = re.search(r'"tabs":\[', s)
    tabs, _ = json.JSONDecoder().raw_decode(s[m.end() - 1:])
    combined = {name for groups in a.COMBINED.values() for name, _ in groups}
    out = {}
    for t in tabs:
        for g in t.get("groups", []):
            if g.get("totals") and g["constellation"] not in combined:
                out[g["constellation"]] = (t["vendor"], g.get("unit") or "", {x["month"]: int(x["n"]) for x in g["totals"]})
    return out


def stores() -> dict:
    """{constellation: (store, catalog collections or None)} from archive_density.TABS."""
    return {label: (store, colls) for _, groups in a.TABS for label, store, colls in groups}


def fetched_at(store: str) -> pd.Timestamp:
    """When the store last counted its newest month: the newest month file's time (cell stores: their counts' time)."""
    folder = a.STORE / store
    if store in DATED:
        path = folder / "totals.json"
    else:
        months = sorted(folder.glob("[0-9][0-9][0-9][0-9]-[0-9][0-9].pkl"))
        if not months:
            return None
        path = months[-1]
    return pd.Timestamp(path.stat().st_mtime, unit="s", tz="UTC")


def new_items(store: str, colls, since: pd.Timestamp) -> dict:
    """{month: acquisitions acquired at or after `since`} in an item store's recent month files."""
    out = {}
    for path in sorted((a.STORE / store).glob("[0-9][0-9][0-9][0-9]-[0-9][0-9].pkl"))[-(a.REFRESH_MONTHS + 1):]:
        t = pd.read_pickle(path)
        if colls:
            t = t[t.collection.isin(colls)]
        t = t.drop_duplicates("acquisition_id")
        n = int((pd.to_datetime(t.datetime, utc=True) >= since).sum())
        if n:
            out[path.stem] = n
    return out


def new_superdove(since: pd.Timestamp, until: pd.Timestamp) -> dict:
    """{month: SuperDove scenes acquired between the two runs' counts}, from Planet's stats."""
    body = {"item_types": ["PSScene"], "interval": "month", "filter": {"type": "AndFilter", "config": [
        {"type": "DateRangeFilter", "field_name": "acquired",
         "config": {"gte": since.strftime("%Y-%m-%dT%H:%M:%SZ"), "lte": until.strftime("%Y-%m-%dT%H:%M:%SZ")}}]
        + a._planet_filter("superdove")}}
    r = a._planet_session().post(f"{a.PLANET_DATA}/stats", json=body, timeout=120)
    r.raise_for_status()
    return {b["start_time"][:7]: int(b["count"]) for b in r.json().get("buckets", []) if b["count"]}


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--page", type=Path, default=a.PAGE)
    p.add_argument("--previous-page", type=Path, help="compare with this page instead of the saved state")
    p.add_argument("--cutoff", action="append", default=[], help="ISO time, or store=ISO time (with --previous-page)")
    args = p.parse_args()
    FOLDER.mkdir(parents=True, exist_ok=True)
    now = pd.Timestamp.now(tz="UTC")
    today = pd.Timestamp.now().strftime("%Y-%m-%d")
    this_month = today[:7]
    current = page_totals(args.page)
    where = stores()
    cutoffs_now = {s: fetched_at(s) for s, _ in where.values() if fetched_at(s) is not None}

    if args.previous_page:
        before = {k: v[2] for k, v in page_totals(args.previous_page).items()}
        default = [c for c in args.cutoff if "=" not in c]
        cut = {s: pd.Timestamp(default[0]) for s in cutoffs_now} if default else {}
        cut.update({c.split("=")[0]: pd.Timestamp(c.split("=", 1)[1]) for c in args.cutoff if "=" in c})
    elif STATE.exists():
        state = json.loads(STATE.read_text())
        before = state["totals"]
        cut = {s: pd.Timestamp(t) for s, t in state["cutoffs"].items()}
    else:
        before = None

    rows = []
    if before is not None:
        for label, (vendor, unit, totals) in current.items():
            if label not in before or label not in where:
                continue
            store, colls = where[label]
            net = {m: n - before[label].get(m, 0) for m, n in totals.items() if n != before[label].get(m, 0)}
            since = cut.get(store)
            if store in WEEKLY and since is not None and cutoffs_now.get(store) == since:   # not counted this run
                rows.append({"date": today, "run": now.strftime("%Y-%m-%dT%H:%MZ"), "vendor": vendor,
                             "constellation": label, "unit": unit, "new_today": "", "backfill_this_month": "",
                             "backfill_earlier": "", "net_new": "", "archive_total": sum(totals.values()), "since": "",
                             "note": WEEKLY[store]})
                continue
            new = None
            if since is not None and sum(net.values()) > 0:
                if store in DATED:
                    new = new_superdove(since, cutoffs_now[store])
                elif store not in UNDATED:
                    new = new_items(store, colls, since)
            row = {"date": today, "run": now.strftime("%Y-%m-%dT%H:%MZ"), "vendor": vendor, "constellation": label,
                   "unit": unit, "net_new": sum(net.values()), "archive_total": sum(totals.values()),
                   "since": since.strftime("%Y-%m-%dT%H:%MZ") if since is not None and new is not None else "",
                   "note": ""}
            if new is None:
                row.update(new_today="", backfill_this_month="", backfill_earlier="")
            else:
                n_new = {m: min(new.get(m, 0), max(net.get(m, 0), 0)) for m in set(new) | set(net)}
                back = {m: max(net.get(m, 0) - n_new.get(m, 0), 0) for m in net}
                row.update(new_today=sum(n_new.values()), backfill_this_month=back.get(this_month, 0),
                           backfill_earlier=sum(v for m, v in back.items() if m != this_month))
            rows.append(row)

    if rows:
        frame = pd.DataFrame(rows, columns=COLUMNS)
        history = pd.read_csv(HISTORY, dtype=str, keep_default_na=False) if HISTORY.exists() else pd.DataFrame(columns=COLUMNS)
        history = pd.concat([history.reindex(columns=COLUMNS, fill_value=""), frame.astype(str)])
        history = history.drop_duplicates(["run", "constellation"], keep="last")
        history.to_csv(HISTORY, index=False)
        print(frame.drop(columns=["run", "since"]).to_string(index=False))
    else:
        print("baseline recorded; additions start with the next run")
    STATE.write_text(json.dumps({"at": now.isoformat(), "totals": {k: v[2] for k, v in current.items()},
                                 "cutoffs": {s: t.isoformat() for s, t in cutoffs_now.items()}}))
    if HISTORY.exists():   # the published copy: public rows only while commercial data is withheld
        history = pd.read_csv(HISTORY, dtype=str, keep_default_na=False)
        if (a.WITHHELD / "HIDDEN").exists():
            history = history[history.vendor.isin(a.PUBLIC)]
        history.to_csv(data_repo.folder("archive_density") / "additions.csv", index=False)


if __name__ == "__main__":
    sys.exit(main())
