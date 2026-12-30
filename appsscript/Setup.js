/**
 * Setup.js — run setupRai() once from the Apps Script editor (no custom menu:
 * main.md §1 wants a plain-looking spreadsheet). The agent also rebuilds the
 * layout at startup (Web App action "setup"). Safe to run again: history and
 * sample commands are kept.
 */

const DEFAULT_SHEET_NAMES = ['Sheet1', 'Trang tính1', 'シート1'];
const SAMPLE_TITLE = 'LỆNH MẪU (sửa được)';
const UI_COLUMN_WIDTHS = [40, 110, 60, 80, 20, 240, 80, 480, 160, 70, 40, 20, 220, 240, 180, 180];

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
  ensureToken_();
}

/**
 * Create or repair the two sheets. Runs unattended at every agent start, so it
 * never deletes a sheet or a sample command. Caller holds the store lock.
 */
function applyLayout_(ss) {
  const data = getDataSheet(ss);
  data.getRange(1, 1, 1, MAIN_HEADERS.length).setValues([MAIN_HEADERS.slice()]);

  const ui = ss.getSheetByName(UI_SHEET) || ss.insertSheet(UI_SHEET, 0);
  // The UI sheet must be visible first: Sheets refuses to hide the last one.
  ui.showSheet();
  data.hideSheet();

  ensureRows_(ui, SAMPLE_HEADER_ROW + 1);
  const columns = ui.getMaxColumns();
  if (columns < UI_COLUMN_WIDTHS.length) {
    ui.insertColumnsAfter(columns, UI_COLUMN_WIDTHS.length - columns);
  }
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

  put(1, 1, [['SESSION']]);
  put(HEADER_ROW, 1, [['#', 'Tên', 'Loại', 'Tình trạng']]);
  put(HEADER_ROW, COLUMN_CONTENT, [['Nội dung', 'Trạng thái', 'Trả lời', 'Ghi chú', 'Giờ', 'id']]);
  put(1, COLUMN_RIGHT, [['GHI CHÚ LỆNH']]);
  put(HEADER_ROW, COLUMN_RIGHT, [
    ['Lệnh', 'Mô tả'],
    ['/help', 'Giải thích chi tiết các lệnh'],
    ['/projects', 'Liệt kê dự án được phép'],
    ['/new <dự án> <claude|codex> [tên]', 'Tạo session và mở luôn'],
    ['/open <số>', 'Chuyển sang session khác'],
    ['/status', 'Tình trạng session đang mở'],
    ['/stop', 'Ngắt lượt đang chạy, giữ session'],
    ['/end', 'Đóng session'],
    ['/resume', 'Mở lại session đã đóng hoặc lỗi'],
    ['/mode <chế độ>', 'Đổi chế độ quyền, không vượt mức máy A'],
    ['/ok', 'Đồng ý hành động đang chờ duyệt'],
    ['/no [lý do]', 'Từ chối hành động đang chờ duyệt'],
  ]);

  put(SAMPLE_HEADER_ROW - 1, COLUMN_RIGHT, [[SAMPLE_TITLE]]);
  put(SAMPLE_HEADER_ROW, COLUMN_RIGHT, [['Lệnh', 'Mô tả', 'Claude', 'Codex']]);
  if (samples.length) put(SAMPLE_HEADER_ROW + 1, COLUMN_RIGHT, samples);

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

/** Generate the agent token once. It is never logged: read it in the editor at
 *  Project Settings > Script properties > AGENT_TOKEN. */
function ensureToken_() {
  const props = PropertiesService.getScriptProperties();
  if (props.getProperty('AGENT_TOKEN')) return;
  const token = Utilities.getUuid() + Utilities.getUuid().replace(/-/g, '');
  props.setProperty('AGENT_TOKEN', token);
  Logger.log('AGENT_TOKEN đã lưu trong Project Settings > Script properties.');
}
