#!/bin/bash
# Daily refresh of the Reference Site Reflectance Check page (html/reference_reflectance.html). Cron on forest202:
#
#   0 3 * * * /home/pmontesa/code/csda_summaries/lib/reference_reflectance_daily.sh
#
# The comparison pipeline's code is in $CODE (repository reference_reflectance: rcn_pipeline.py, rcn_networks.py,
# rcn_public.py, rcn_hyper.py, fetch/); its data and results in $RCN (RCN_DATA):
# 1. RadCalNet: new files from the RadCalNet portal (get_radcalnet.py; credentials [RadCalNet]), then parsed.
# 2. AERONET-OC: NASA's bulk files, downloaded only when rebuilt (Sundays); then the network tables (HYPERNETS' Zenodo
#    releases are fixed versions, downloaded by hand: get_hypernets.sh).
# 3. CSDA: every optical item covering a site window, then only new windows read, surface and PlanetScope top of
#    atmosphere (CSDA API; credentials [EarthData] username and password).
# 4. Landsat 8/9 and Sentinel-2A/B/C: the last 30 days searched again, new windows read (rcn_public.py; public).
# 5. compare, export and the response curves; the page (reference_reflectance.py build); push the data repository,
#    then commit and push the page alone ("Reference reflectance: daily refresh <date>").
# A download or read step that fails is logged and the rest go on with what they have; nothing is published unless
# compare, export and the page build all succeed. CSDA's Maxar archive in CMR (rcn_maxar.py) ended in 2024: not refreshed.
#
# By hand: lib/reference_reflectance_daily.sh [--no-push]
# One run at a time. Logs: $RCN/logs/<date>/ (run.log, then one per step), kept 60 days.
set -u
RCN=/explore/nobackup/people/pmontesa/radcalnet_compare
CODE=/home/pmontesa/code/reference_reflectance
export RCN_DATA=$RCN
REPO=/home/pmontesa/code/csda_summaries
PY12=/panfs/ccds02/app/modules/jupyter/ilab/pytorch-kernel-current/bin/python3.12
PY=/panfs/ccds02/app/modules/jupyter/ilab/tensorflow-kernel/bin/python
LOGS=$RCN/logs/$(date +%Y%m%d)
mkdir -p "$LOGS"
say() { echo "$(date '+%F %T') $*" >> "$LOGS/run.log"; }
exec 9>"$RCN/logs/.lock"
flock -n 9 || { say "a previous run is still going; skipped"; exit 0; }
export USE_PYGEOS=0 PYTHONWARNINGS=ignore
step() {   # step <name> <command...>: logged to <name>.log
    local name=$1; shift
    say "$name"
    "$@" 2>&1 | grep --line-buffered -v 'PROJ\|Warning' > "$LOGS/$name.log"
    local s=${PIPESTATUS[0]}; [ "$s" = 0 ] || say "FAILED: $name (exit $s)"; return "$s"
}

say "start on $(hostname)"
cd "$RCN" || exit 1
step radcalnet_get $PY12 -u $CODE/get_radcalnet.py /explore/nobackup/projects/CSDA_eval/data/radcalnet
step radcalnet $PY12 -u $CODE/rcn_pipeline.py radcalnet
step aeronet_get bash $CODE/fetch/get_aeronet_oc.sh
step networks $PY12 -u $CODE/rcn_pipeline.py networks
if step search $PY12 -u $CODE/rcn_pipeline.py search; then
    step extract $PY12 -u $CODE/rcn_pipeline.py extract 8
    step extract_toa $PY12 -u $CODE/rcn_pipeline.py extract_toa 8
    step hyper_extract $PY12 -u $CODE/rcn_hyper.py extract 8
fi
step public_search $PY12 -u $CODE/rcn_public.py search 30 && step public_extract $PY12 -u $CODE/rcn_public.py extract 16
step compare $PY12 -u $CODE/rcn_pipeline.py compare || { say "not published"; exit 1; }
step export $PY12 -u $CODE/rcn_pipeline.py export || { say "not published"; exit 1; }
step rsr $PY12 -u $CODE/rcn_pipeline.py rsr
cd "$REPO/lib" || exit 1
step build $PY -u reference_reflectance.py build || { say "not published"; exit 1; }
[ "${1:-}" = --no-push ] && { say "built, not pushed (--no-push)"; exit 0; }

msg="Reference reflectance: daily refresh $(date +%F)"
"$PY" -c "import data_repo; data_repo.push('$msg')" >> "$LOGS/run.log" 2>&1 || { say "FAILED: data repository push"; exit 1; }
git -C "$REPO" diff --quiet -- html/reference_reflectance.html && say "page unchanged (data pushed)"
git -C "$REPO" diff --quiet -- html/reference_reflectance.html || for try in 1 2 3; do   # another page may be committing at the same moment
    git -C "$REPO" commit -q -m "$msg" -- html/reference_reflectance.html && git -C "$REPO" push -q origin HEAD:master && { say "published"; break; }
    sleep 60
done
find "$RCN/logs" -mindepth 1 -maxdepth 1 -type d -mtime +60 -exec rm -r {} +
grep -q FAILED "$LOGS/run.log" && exit 1 || exit 0
