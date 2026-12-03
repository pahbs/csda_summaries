/**
 * Apply recorded edits to the CSDA Vendor Specs sheet: 2 cells (firesat_2026-12-03, terra_2026-12-03), 2 not yet in the sheet.
 * Written by csda_summaries lib/vendor_specs.py (apps_script) from specs/edits_log.csv on 2026-12-03.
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
  {"edit_id": "367", "batch": "terra_2026-12-03", "cell": "J86", "label": "Terra MODIS", "field": "Mission Status", "before": "Operational", "after": "Retired", "source": "agency page", "source_url": "https://www.earthdata.nasa.gov/data/alerts-outages/new-terra-observations-ended-december-1-2026", "note": "historical data remain available"},
  {"edit_id": "725", "batch": "firesat_2026-12-03", "cell": "Q28", "label": "FireSat MS IR Rad", "field": "Swath Width (km)", "before": "14", "after": "1500", "source": "vendor page", "source_url": "https://earthfirealliance.org/news-article/first-wildfire-images-from-firesat-protoflight/", "note": "1,500 km observation swath (eoPortal, Earth Fire Alliance); the sheet had 14"}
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
