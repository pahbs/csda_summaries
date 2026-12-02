/**
 * Apply recorded edits to the CSDA Vendor Specs sheet: 5 cells (public_check_2026-12-02_orbit_types), 2 not yet in the sheet.
 * Written by csda_summaries lib/vendor_specs.py (apps_script) from specs/edits_log.csv on 2026-12-02.
 *
 * Use: open the spreadsheet > Extensions > Apps Script, paste this file, save.
 *   1. Run previewEdits: changes nothing; the log (View > Logs / Execution log) lists what would change.
 *   2. Run applyEdits: writes the cells and adds one row per edit to the tab 'Edit log' (result 'written', or
 *      'already in sheet' for an edit made earlier that the tab does not list yet).
 * A cell is written only if the column header matches the field and the cell still shows the 'before' value
 * (a cell edited since the record was made is skipped and listed). A cell the sheet rejects (e.g. data
 * validation) is skipped and listed; the run goes on. Running applyEdits again writes nothing new and adds no
 * duplicate rows to 'Edit log'.
 */
const SHEET_ID = '13MrpqFtAOqQY9WdW9lHNsqjCbG-e3VQkEDbHOGIKa6k';
const TAB_GID = 1094438485;
const LOG_TAB = 'Edit log';
const EMPTY = '(empty)';
const EDITS = [
  {"edit_id": "333", "batch": "public_check_2026-12-02_orbit_types", "cell": "M15", "label": "Global Gen 3", "field": "Orbit Type", "before": "Sun-synchronous", "after": "mid-inclination LEO", "source": "launch reports", "source_url": "https://spaceflightnow.com/2025/02/18/rocket-lab-to-launch-blacksky-gen-3-satellite-on-60th-electron-flight/", "note": "first Gen-3: 470 km circular at 59°; second: mid-inclination 470 km (Rocket Lab); third: 468 x 477 km at 42° (Space Force catalog, Spaceflight Now 2025-11-27)"},
  {"edit_id": "334", "batch": "public_check_2026-12-02_orbit_types", "cell": "M14", "label": "Global Gen 2", "field": "Orbit Type", "before": "Sun-synchronous", "after": "mid-inclination LEO", "source": "secondary", "source_url": "https://www.eoportal.org/satellite-missions/blacksky-constellation", "note": "eoPortal (the row's reference): drifting orbits ~430 km, 42° inclination; Rocket Lab Gen-2 launches to 430 km circular"},
  {"edit_id": "335", "batch": "public_check_2026-12-02_orbit_types", "cell": "O15", "label": "Global Gen 3", "field": "Orbit Period (min)", "before": "(empty)", "after": "~94", "source": "computed", "source_url": "", "note": "circular orbit at 470 km: 94.0 min"},
  {"edit_id": "336", "batch": "public_check_2026-12-02_orbit_types", "cell": "O18", "label": "Pelican Gen 2", "field": "Orbit Period (min)", "before": "(empty)", "after": "~93", "source": "computed", "source_url": "", "note": "circular orbit at 440 km: 93.4 min"},
  {"edit_id": "337", "batch": "public_check_2026-12-02_orbit_types", "cell": "O20", "label": "Pelican Gen 1", "field": "Orbit Period (min)", "before": "(empty)", "after": "~93", "source": "computed", "source_url": "", "note": "circular orbit at 440 km: 93.4 min"}
];

function previewEdits() { run_(false); }
function applyEdits() { run_(true); }

function same_(a, b) {
  if (a === b) return true;
  const num = /^\d+(\.\d+)?$/;
  return num.test(a) && num.test(b) && Number(a) === Number(b);
}

function run_(write) {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  if (ss.getId() !== SHEET_ID) throw new Error('Wrong spreadsheet: run this from the CSDA Vendor Specs sheet.');
  const sh = ss.getSheets().find(s => s.getSheetId() === TAB_GID);
  if (!sh) throw new Error('Vendor Specs tab (gid ' + TAB_GID + ') not found.');
  const counts = {written: 0, 'already new value': 0, 'skipped: header differs': 0, 'skipped: cell changed': 0,
                  'skipped: sheet rejected': 0};
  const logRows = [], stamp = Utilities.formatDate(new Date(), Session.getScriptTimeZone(), 'yyyy-MM-dd HH:mm');
  let lg = ss.getSheetByName(LOG_TAB);
  const logged = new Set();                    // batch|edit_id already in the 'Edit log' tab
  if (lg && lg.getLastRow() > 1)
    lg.getRange(2, 3, lg.getLastRow() - 1, 2).getDisplayValues().forEach(r => logged.add(r[1] + '|' + r[0]));
  const row = (result, e) => [stamp, result, e.edit_id, e.batch, e.cell, e.label, e.field, e.before, e.after,
                              e.source, e.source_url, e.note];
  for (const e of EDITS) {
    const rng = sh.getRange(e.cell);
    const header = String(sh.getRange(1, rng.getColumn()).getDisplayValue()).trim();
    const now = String(rng.getDisplayValue()).trim() || EMPTY;
    let result;
    if (header !== e.field.trim()) result = 'skipped: header differs';
    else if (same_(now, e.after)) result = 'already new value';
    else if (!same_(now, e.before)) result = 'skipped: cell changed';
    else {
      result = 'written';
      if (write) {
        try {
          if (e.after === EMPTY) rng.clearContent();
          else {
            if (/^\d+(\.\d+)?-\d+(\.\d+)?$/.test(e.after)) rng.setNumberFormat('@');   // a range ('1-2'), not a date
            rng.setValue(e.after);
            if (/^\d{4}-\d{2}-\d{2}$/.test(e.after)) rng.setNumberFormat('yyyy-mm-dd');
          }
          SpreadsheetApp.flush();              // surface a validation error on this cell, not a later one
        } catch (err) {
          result = 'skipped: sheet rejected';
          Logger.log(['skipped: sheet rejected', e.cell, e.label, e.field, 'after: ' + e.after, String(err.message || err)].join(' | '));
        }
      }
    }
    counts[result]++;
    if (write && !logged.has(e.batch + '|' + e.edit_id)) {
      if (result === 'written') logRows.push(row('written', e));
      else if (result === 'already new value') logRows.push(row('already in sheet', e));
    }
    if (result !== 'written' && result !== 'already new value' && result !== 'skipped: sheet rejected' || !write && result === 'written')
      Logger.log([write ? result : 'would write', e.cell, e.label, e.field,
                  'now: ' + now, 'before: ' + e.before, 'after: ' + e.after].join(' | '));
  }
  if (write && logRows.length) {
    if (!lg) {
      lg = ss.insertSheet(LOG_TAB);
      lg.appendRow(['logged', 'result', 'edit_id', 'batch', 'cell', 'sensor', 'field', 'before', 'after', 'source',
                    'source_url', 'note']);
      lg.setFrozenRows(1);
    }
    lg.getRange(lg.getLastRow() + 1, 1, logRows.length, logRows[0].length).setNumberFormat('@').setValues(logRows);
  }
  Logger.log((write ? 'Applied: ' : 'Preview: ') + JSON.stringify(counts));
}
