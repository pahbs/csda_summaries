"""Monthly rebuild of html/vendor_specs.html with revisit from tracked orbits (run by lib/vendor_specs_monthly.sh).

Runs the steps of notebooks/csda_specs_compare.ipynb that the page needs, with the notebook's own settings (its
configuration cell: sheet, labels, edit record, revisit settings, page path), but writes only the page. The edit record,
the Apps Scripts, the QA table and the sheet's revisit columns stay as the notebook last left them; edits are read from
the record, so a new edit batch reaches the page once the notebook has recorded it.

Needs the newest tracked passes (python lib/orbits.py) and the archive density store for the satellites acquiring.
Usage, from notebooks/ (the notebook's paths are relative to it): python ../lib/vendor_specs_monthly.py
"""
import json
import sys
from pathlib import Path

LIB = Path(__file__).resolve().parent
sys.path.insert(0, str(LIB))

import pandas as pd

import orbits
import vendor_specs as vs

NOTEBOOK = LIB.parent / "notebooks" / "csda_specs_compare.ipynb"


def settings() -> dict:
    """The notebook's configuration cell (the code cell that defines LABELS), run on its own."""
    cells = json.loads(NOTEBOOK.read_text())["cells"]
    src = next("".join(c["source"]) for c in cells if c["cell_type"] == "code" and "LABELS = " in "".join(c["source"]))
    ns = {"vs": vs, "pd": pd, "Path": Path}
    exec(src, ns)
    return ns


def main() -> None:
    c = settings()
    sheet = vs.load(vs.csv_url(c["SHEET_ID"], c["GID"]))
    raw, log = vs.apply_edits(sheet, vs.load_edit_log(c["EDIT_LOG"]))
    issues = vs.qa_checks(raw)
    shifted = sorted(issues.loc[issues.check == "shifted cells?", "sheet_row"].unique())
    all_groups = vs.constellations(raw, labels=c["LABELS"], drop_rows=shifted)
    print(f"{len(sheet)} sensors, {len(log)} recorded edits, {len(all_groups)} constellation groups", flush=True)

    tracked, date, months = {}, orbits.latest_passes_date(), orbits.recent_months(3)
    if date:
        tracked = orbits.load_tracked(date)
        sats = orbits.resolve(orbits.fetch_gp(max_age_h=72))
        tracked = orbits.apply_activity(tracked, orbits.acquiring(sats, months), orbits.fleet_counts(orbits.fetch_satcat()))
        tracked = {c["LABELS"].get(k, k): v for k, v in tracked.items()}
        unknown = sorted(set(tracked) - set(all_groups.group))
        print(f"passes of {date}; acquiring = images in {months[0]} to {months[-1]}"
              + (f"; not dashboard groups (fix specs/orbit_manifest.csv or LABELS): {unknown}" if unknown else ""), flush=True)
    else:
        print("no tracked passes: every constellation idealized", flush=True)

    rv, rv_inputs = vs.revisit(raw, all_groups, cap_deg=c["REVISIT_CAP_DEG"], sun_min_deg=c["SUN_MIN_DEG"], tracked=tracked)
    path = vs.write_dashboard(raw, all_groups, issues, log, c["DASHBOARD"],
                              sheet_url=f"https://docs.google.com/spreadsheets/d/{c['SHEET_ID']}/edit?gid={c['GID']}",
                              revisit=(rv, rv_inputs, tracked))
    print("wrote", path, flush=True)


if __name__ == "__main__":
    main()
