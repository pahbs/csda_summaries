// Archive Daily Additions sheet: copies the archive density run's daily files from the CSDA summaries data site into
// this sheet's tabs, which the "Archive daily additions" dashboard reads:
//   additions    what each run added to the vendors' catalogs, new acquisitions vs backfill (archive_density_additions.py)
//   csda         what each run found new in CSDA's own catalog, per collection and product (csda_holdings_daily.py)
//   csda_items   the new CSDA items themselves, the last 90 days
//
// Set up once: in the sheet, Extensions > Apps Script, paste this file, save, select install and press Run (it asks for
// permission to fetch the URLs and edit this sheet). It then looks at the files every 10 minutes and rewrites a tab only
// when its file has changed, so the sheet follows each nightly job (CSDA holdings about 3:30 am, density about 5:30 am)
// within about 10 minutes of it publishing, and a job re-run by hand too. forceRefresh rewrites every tab at once.
const BASE = 'https://pahbs.github.io/csda_summaries_data/archive_density/';
const SOURCES = [
  {file: 'additions.csv', tab: 'additions'},
  {file: 'csda_additions.csv', tab: 'csda'},
  {file: 'csda_new_items.csv', tab: 'csda_items'},
];
const EVERY_MINUTES = 10;   // Apps Script allows 1, 5, 10, 15 or 30

// The trigger calls this with an event object; only forceRefresh passes true. A failed fetch is logged and tried again
// at the next check (a forced run throws instead, so it shows when run by hand).
function refresh(force) {
  force = force === true;
  const book = SpreadsheetApp.getActiveSpreadsheet();
  const seen = PropertiesService.getScriptProperties();
  const failed = [];
  SOURCES.forEach((s) => {
    const response = UrlFetchApp.fetch(BASE + s.file + '?t=' + Date.now(), {muteHttpExceptions: true});
    if (response.getResponseCode() !== 200) { failed.push(s.file + ': HTTP ' + response.getResponseCode()); return; }
    const text = response.getContentText();
    const digest = Utilities.base64Encode(Utilities.computeDigest(Utilities.DigestAlgorithm.SHA_256, text));
    const sheet = book.getSheetByName(s.tab);
    if (!force && sheet && seen.getProperty(s.file) === digest) return;   // unchanged since the last copy
    const rows = Utilities.parseCsv(text);
    if (!rows.length || rows[0][0] !== 'date') { failed.push(s.file + ': not in the expected form'); return; }
    const tab = sheet || book.insertSheet(s.tab);
    tab.clearContents();
    const range = tab.getRange(1, 1, rows.length, rows[0].length);
    range.setNumberFormat('@');   // keep dates, times, ids and counts as written
    range.setValues(rows);
    seen.setProperty(s.file, digest);
  });
  if (!failed.length) return;
  const message = 'Not refreshed: ' + failed.join('; ');   // the other tabs were refreshed
  if (force) throw new Error(message);
  console.log(message);
}

function forceRefresh() {
  refresh(true);
}

function install() {
  ScriptApp.getProjectTriggers().forEach((t) => ScriptApp.deleteTrigger(t));
  ScriptApp.newTrigger('refresh').timeBased().everyMinutes(EVERY_MINUTES).create();
  try {
    refresh(true);
  } catch (e) {
    console.log(e.message + ' (the files appear after the next daily run)');
  }
}
