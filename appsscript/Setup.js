/**
 * Setup.js — run setupRai() once from the Apps Script editor (no custom menu:
 * main.md §1 wants a plain-looking spreadsheet). The agent also rebuilds the
 * layout at startup (Web App action "setup"). Safe to run again: history and
 * sample commands are kept.
 */

const DEFAULT_SHEET_NAMES = ['Sheet1', 'Trang tính1', 'シート1'];
const SAMPLE_TITLE = 'LỆNH MẪU (sửa được)';
// Narrow enough for M:Q to fit on a 1920px screen.
const UI_COLUMN_WIDTHS = [60, 110, 60, 80, 20, 240, 80, 420, 160, 70, 40, 20, 110, 110, 150, 150, 90];

// Frozen rows of the right region: group name, then up to three commands.
const COMMAND_GROUPS = [
  ['TRA CỨU', '/help', '/projects', '/status · /context'],
  ['SESSION', '/new · /delete', '/open', '/resume'],
  ['LƯỢT CHẠY', '/stop', '/end', '/mode · /model'],
  ['DUYỆT · NGỮ CẢNH', '/ok · /no', '/clear', '/compact'],
];

function setupRai() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();

  // Views from the previous layout are replaced by the single sheet.
  ['SESSION', 'Lệnh', 'Duyệt'].forEach(function (name) {
    const old = ss.getSheetByName(name);
    if (old) ss.deleteSheet(old);
  });

  withStore(ss, function (store) {
    applyLayout_(ss);
    renderAll_(ss, store);
  });
  DEFAULT_SHEET_NAMES.forEach(function (name) {
    const blank = ss.getSheetByName(name);
    if (blank && blank.getLastRow() === 0) ss.deleteSheet(blank);
  });
  PropertiesService.getScriptProperties().setProperty(SPREADSHEET_ID_PROPERTY, ss.getId());
  ensureToken_('AGENT_TOKEN');
  ensureToken_('CLIENT_TOKEN');
}

/**
 * Create or repair the two sheets. Runs unattended at every agent start, so it
 * never deletes a sheet or a sample command. Caller holds the store lock.
 */
function applyLayout_(ss) {
  const data = getDataSheet(ss);
  ensureColumns_(data, MAIN_HEADERS.length);
  data.getRange(1, 1, 1, MAIN_HEADERS.length).setValues([MAIN_HEADERS.slice()]);

  const ui = ss.getSheetByName(UI_SHEET) || ss.insertSheet(UI_SHEET, 0);
  // The UI sheet must be visible first: Sheets refuses to hide the last one.
  ui.showSheet();
  data.hideSheet();

  ensureRows_(ui, SAMPLE_HEADER_ROW + 1);
  ensureColumns_(ui, UI_COLUMN_WIDTHS.length);
  // merge() below throws when it cuts through a merge made by hand.
  ui.getRange(1, 1, ui.getMaxRows(), ui.getMaxColumns()).breakApart();
  ui.showColumns(1, UI_COLUMN_WIDTHS.length);
  const samples = takeSamples_(ui);
  ensureRows_(ui, SAMPLE_HEADER_ROW + samples.length);

  const put = function (row, column, values) {
    ui.getRange(row, column, values.length, values[0].length).setValues(
      values.map(function (line) {
        return line.map(safeText);
      })
    );
  };

  put(PROJECT_ROW, 1, [['Dự án']]);
  put(SESSION_ROW, 1, [['Session']]);
  put(HEADER_ROW, 1, [['#', 'Tên', 'Loại', 'Tình trạng']]);
  put(HEADER_ROW, COLUMN_CONTENT, [['Nội dung', 'Trạng thái', 'Trả lời', 'Ghi chú', 'Giờ', 'id']]);
  COMMAND_GROUPS.forEach(function (group, i) {
    put(1, COLUMN_RIGHT + i, group.map(function (name) {
      return [name];
    }));
  });
  put(1, COLUMN_QUICK_SAMPLES, [['MẪU']]);

  put(SAMPLE_HEADER_ROW - 1, COLUMN_RIGHT, [[SAMPLE_TITLE]]);
  put(SAMPLE_HEADER_ROW, COLUMN_RIGHT, [['Lệnh', 'Mô tả', 'Claude', 'Codex']]);
  if (samples.length) put(SAMPLE_HEADER_ROW + 1, COLUMN_RIGHT, samples);

  ['B1:D1', 'B2:D2', 'F3:J3'].forEach(function (a1) {
    ui.getRange(a1).merge();
  });

  // Pickers: plain text, so a project named "01" or "1-2" stays as it is.
  ui.getRange('B1:D2').setNumberFormat('@');

  // Input box: plain text so "=..." is never evaluated as a formula.
  ui.getRange('F2:J2').merge().setNumberFormat('@');
  ui.getRange('F2:J2').setBorder(true, true, true, true, false, false);
  put(INPUT_ROW, COLUMN_CONTENT - 1, [['›']]);
  UI_COLUMN_WIDTHS.forEach(function (width, i) {
    ui.setColumnWidth(i + 1, width);
  });
  ui.hideColumns(COLUMN_ROW_ID);
  ui.setFrozenRows(HEADER_ROW);
  ui.getRange('F:H').setWrap(true);
  ui.getRange('A:P').setVerticalAlignment('top');
}

/**
 * Sample commands to write back: none when they are already in place, the
 * default one on a new sheet. When inserted or deleted rows/columns moved the
 * block, lift it out and clear the region (the rest is rendered from _data).
 */
function takeSamples_(ui) {
  const values = ui.getDataRange().getValues();
  const titleRow = SAMPLE_HEADER_ROW - 2; // 0-based
  if (values[titleRow] && values[titleRow][COLUMN_RIGHT - 1] === SAMPLE_TITLE) return [];

  const row = values.findIndex(function (line) {
    return line.indexOf(SAMPLE_TITLE) >= 0;
  });
  if (row < 0) {
    // New sheet, or the user renamed the title: never write over their rows.
    const used = values.slice(SAMPLE_HEADER_ROW).some(function (line) {
      return line.slice(COLUMN_RIGHT - 1, COLUMN_RIGHT + 3).join('') !== '';
    });
    return used ? [] : [['/review', 'Review code', 'Review {noidung}', 'Review {noidung}']];
  }

  const column = values[row].indexOf(SAMPLE_TITLE);
  const samples = values
    .slice(row + 2)
    .map(function (line) {
      return [0, 1, 2, 3].map(function (i) {
        return cellToString_(line[column + i]);
      });
    })
    .filter(function (line) {
      return line.join('') !== '';
    });
  const width = Math.min(values[0].length, Math.max(UI_COLUMN_WIDTHS.length, column + 4));
  ui.getRange(1, 1, values.length, width).clearContent();
  return samples;
}

/** Generate one token, once. It is never logged: read it in the editor at
 *  Project Settings > Script properties. AGENT_TOKEN is the AI server's,
 *  CLIENT_TOKEN is the All-in-One client's. */
function ensureToken_(propertyName) {
  const props = PropertiesService.getScriptProperties();
  if (props.getProperty(propertyName)) return;
  const token = Utilities.getUuid() + Utilities.getUuid().replace(/-/g, '');
  props.setProperty(propertyName, token);
  Logger.log(propertyName + ' đã lưu trong Project Settings > Script properties.');
}
