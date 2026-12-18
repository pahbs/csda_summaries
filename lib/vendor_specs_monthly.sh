#!/bin/bash
# Monthly refresh of the vendor specs page's revisit (cron on forest202: 0 9 3 * *, the 3rd at 9 am, after the daily
# archive density refresh, which starts at 1:30 am and ends by about 8, has counted the month just ended):
#   1. lib/orbits.py: CelesTrak's orbital elements and satellite catalog, a year of passes for every tracked satellite
#      (~20 min; writes specs/tracked_satellites.csv)
#   2. lib/vendor_specs_monthly.py: rebuilds html/vendor_specs.html (tracked revisit, satellites acquiring in the last
#      three full months); writes nothing else in specs/
#   3. keeps only the newest passes (1.8 GB each) and two months of CelesTrak downloads
#   4. commits and pushes html/vendor_specs.html and specs/tracked_satellites.csv only
# Logs: /explore/nobackup/people/pmontesa/orbits/logs/YYYYMMDD/. Usage: vendor_specs_monthly.sh [--no-push]
set -u
REPO=/home/pmontesa/code/csda_summaries
PYTHON=/explore/nobackup/people/pmontesa/envs/orbits/bin/python    # tensorflow-kernel's packages plus sgp4
CACHE=/explore/nobackup/people/pmontesa/orbits
LOGS=$CACHE/logs/$(date +%Y%m%d)
mkdir -p "$LOGS"
say() { echo "$(date '+%F %T') $*" >> "$LOGS/run.log"; }
exec 9>"$CACHE/logs/.lock"
flock -n 9 || { say "a previous run is still going; skipped"; exit 0; }
export USE_PYGEOS=0 PYTHONWARNINGS=ignore
say "start on $(hostname)"

DAY=$(date -u +%F)
(cd "$REPO/lib" && "$PYTHON" -u orbits.py "$DAY") >> "$LOGS/orbits.log" 2>&1 || { say "FAILED: orbits.py"; exit 1; }
say "passes of $DAY saved"
(cd "$REPO/notebooks" && "$PYTHON" -u ../lib/vendor_specs_monthly.py) >> "$LOGS/build.log" 2>&1 || { say "FAILED: page build"; exit 1; }
say "page built"

ls -d "$CACHE"/passes/????-??-?? 2>/dev/null | head -n -1 | xargs -r rm -r
find "$CACHE" -maxdepth 1 \( -name 'gp_active_*.json' -o -name 'satcat_*.csv' \) -mtime +62 -delete

[ "${1:-}" = --no-push ] && { say "built, not pushed (--no-push)"; exit 0; }
FILES="html/vendor_specs.html specs/tracked_satellites.csv"
if git -C "$REPO" diff --quiet -- $FILES; then
    say "no change to publish"
else
    msg="Vendor Specs: monthly revisit refresh $(date +%F)"
    git -C "$REPO" commit -q -m "$msg" -- $FILES && git -C "$REPO" push -q origin HEAD:master \
        && say "published" || say "FAILED: commit or push"
fi
find "$CACHE/logs" -mindepth 1 -maxdepth 1 -type d -mtime +400 -exec rm -r {} +
grep -q FAILED "$LOGS/run.log" && exit 1 || exit 0
