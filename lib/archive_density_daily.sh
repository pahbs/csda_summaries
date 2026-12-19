#!/bin/bash
# Daily refresh of the Earth Observation Archive Density page (html/archive_density.html). Cron on forest202, started at
# 1:30 am right after the first look (one line, so the two never search the same vendor APIs at once):
#
#   30 1 * * * /home/pmontesa/code/csda_summaries/lib/first_look_daily.sh; /home/pmontesa/code/csda_summaries/lib/archive_density_daily.sh
#
# 1. Fetch:   every constellation in archive_density.VENDORS searches its last 3 months again (new and late acquisitions),
#             all side by side. SuperDove (and Dove-R / Dove-Classic, until counted) then recount their days; Landsat,
#             Sentinel-2 and SuperDove their satellites.
#             A month whose search fails keeps its previous counts; a vendor that fails keeps all of them.
#             SuperDove's counts (about 96,000 Planet stats requests, one per land cell) and satellites are refreshed on
#             Sundays only (SUPERDOVE_DAY; SUPERDOVE=now to force); other nights keep the stored counts.
#             What CSDA holds is checked separately, after the reference reflectance job (lib/csda_holdings_daily.sh).
# 2. Build:   the page, and its data files in the data repository (lib/data_repo.py); then what the run added, new
#             acquisitions and backfill per constellation (lib/archive_density_additions.py, archive_density/additions.csv).
# 3. Publish: push the data repository, then commit and push the page alone ("Archive density: daily refresh <date>").
#
# By hand: lib/archive_density_daily.sh [--no-push]   (--no-push: fetch and build only)
# One run at a time. Logs: $STORE/logs/<date>/ (run.log, then one per step), kept 90 days.
set -u
STORE=${ARCHIVE_DENSITY_STORE:-/explore/nobackup/people/pmontesa/multistac/global_analysis/monthly_fp}
REPO=/home/pmontesa/code/csda_summaries
PYTHON=/panfs/ccds02/app/modules/jupyter/ilab/tensorflow-kernel/bin/python
SUPERDOVE_DAY=7   # date +%u: 7 = Sunday
LOGS=$STORE/logs/$(date +%Y%m%d)
mkdir -p "$LOGS"
say() { echo "$(date '+%F %T') $*" >> "$LOGS/run.log"; }
exec 9>"$STORE/logs/.lock"
flock -n 9 || { say "a previous run is still going; skipped"; exit 0; }
export USE_PYGEOS=0 PYTHONWARNINGS=ignore
cd "$REPO/lib" || exit 1
step() {   # step <command> [vendor]: one archive_density.py step, logged to <command>_<vendor>.log
    "$PYTHON" -u archive_density.py "$@" 2>&1 | grep --line-buffered -v 'PROJ:' >> "$LOGS/$1_${2:-page}.log"
    local s=${PIPESTATUS[0]}; [ "$s" = 0 ] || say "FAILED: $* (exit $s)"; return "$s"
}

say "start on $(hostname)"
for v in $("$PYTHON" -c 'import archive_density as a; print(*a.VENDORS)' 2>/dev/null); do
    case $v in
        superdove)   # fetch counts the days too (one request per land cell): weekly, to spare Planet's API
            if [ "$(date +%u)" = "$SUPERDOVE_DAY" ] || [ "${SUPERDOVE:-}" = now ]; then (step fetch $v && step satellites $v) &
            else say "superdove: stored counts kept (refreshed on day $SUPERDOVE_DAY of the week)"; fi ;;
        dover|doveclassic) (step fetch $v && step days $v) & ;;   # retired in 2022: return at once once counted
        landsat|sentinel2) (step fetch $v && step satellites $v) & ;;
        *)                 step fetch $v & ;;
    esac
done
wait
step build || exit 1
"$PYTHON" -u archive_density_additions.py 2>&1 | grep -v 'PROJ:' >> "$LOGS/additions.log"
[ "${PIPESTATUS[0]}" = 0 ] || say "FAILED: additions (the page is still published)"
[ "${1:-}" = --no-push ] && { say "built, not pushed (--no-push)"; exit 0; }

msg="Archive density: daily refresh $(date +%F)"
"$PYTHON" -c "import data_repo; data_repo.push('$msg')" >> "$LOGS/run.log" 2>&1 || { say "FAILED: data repository push"; exit 1; }
git -C "$REPO" commit -q -m "$msg" -- html/archive_density.html && git -C "$REPO" push -q origin HEAD:master \
    && say "published" || say "FAILED: page commit or push (data repository is pushed)"
find "$STORE/logs" -mindepth 1 -maxdepth 1 -type d -mtime +90 -exec rm -r {} +
grep -q FAILED "$LOGS/run.log" && exit 1 || exit 0
