#!/bin/bash
# Daily check of what CSDA holds (lib/csda_holdings_daily.py), then the data repository push that publishes
# archive_density/csda_additions.csv and csda_new_items.csv for the Archive daily additions Sheet (copied at 9 am).
# Cron on forest202, right after the reference reflectance job, so the two never query the CSDA STAC at once:
#
#   0 3 * * * /home/pmontesa/code/csda_summaries/lib/reference_reflectance_daily.sh; /home/pmontesa/code/csda_summaries/lib/csda_holdings_daily.sh
#
# Planet is listed in full on the 1st of the month only (see csda_holdings_daily.py). One run at a time.
# Log: $STORE/logs/<date>/csda.log (with the density logs, kept 90 days).   By hand: lib/csda_holdings_daily.sh [--no-push]
set -u
STORE=${ARCHIVE_DENSITY_STORE:-/explore/nobackup/people/pmontesa/multistac/global_analysis/monthly_fp}
REPO=/home/pmontesa/code/csda_summaries
PYTHON=/panfs/ccds02/app/modules/jupyter/ilab/tensorflow-kernel/bin/python
LOGS=$STORE/logs/$(date +%Y%m%d)
mkdir -p "$LOGS"
LOG=$LOGS/csda.log
say() { echo "$(date '+%F %T') $*" >> "$LOG"; }
exec 9>"$STORE/logs/.csda_lock"
flock -n 9 || { say "a previous run is still going; skipped"; exit 0; }
export USE_PYGEOS=0 PYTHONWARNINGS=ignore
cd "$REPO/lib" || exit 1
say "start on $(hostname)"
"$PYTHON" -u csda_holdings_daily.py 2>&1 | grep --line-buffered -v 'PROJ:' >> "$LOG"
[ "${PIPESTATUS[0]}" = 0 ] || { say "FAILED: CSDA holdings check"; exit 1; }
[ "${1:-}" = --no-push ] && { say "checked, not pushed (--no-push)"; exit 0; }
"$PYTHON" -c "import data_repo; data_repo.push('CSDA holdings: daily check $(date +%F)')" >> "$LOG" 2>&1 \
    && say "published" || { say "FAILED: data repository push"; exit 1; }
