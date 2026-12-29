/**
 * Setup.js — run setupRai() once from the Apps Script editor (no custom menu:
 * main.md §1 wants a plain-looking spreadsheet). Safe to run again: history and
 * sample commands are kept.
 */

function setupRai() {
  const ss = getSpreadsheet();

  const data = getDataSheet();
  data.getRange(1, 1, 1, MAIN_HEADERS.length).setValues([MAIN_HEADERS.slice()]);
  data.hideSheet();

  // Views from the previous layout are replaced by the single sheet.
  ['SESSION', 'Lệnh', 'Duyệt'].forEach(function (name) {
    const old = ss.getSheetByName(name);
    if (old) ss.deleteSheet(old);
  });

  const ui = ss.getSheetByName(UI_SHEET) || ss.insertSheet(UI_SHEET, 0);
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

  put(SAMPLE_HEADER_ROW - 1, COLUMN_RIGHT, [['LỆNH MẪU (sửa được)']]);
  put(SAMPLE_HEADER_ROW, COLUMN_RIGHT, [['Lệnh', 'Mô tả', 'Claude', 'Codex']]);
  if (!ui.getRange(SAMPLE_HEADER_ROW + 1, COLUMN_RIGHT).getValue()) {
    put(SAMPLE_HEADER_ROW + 1, COLUMN_RIGHT, [
      ['/review', 'Review code', 'Review {noidung}', 'Review {noidung}'],
    ]);
  }

  // Input box: plain text so "=..." is never evaluated as a formula.
  ui.getRange('F2:J2').merge().setNumberFormat('@');
  ui.getRange('F2:J2').setBorder(true, true, true, true, false, false);
  put(INPUT_ROW, COLUMN_CONTENT - 1, [['›']]);
  [40, 110, 60, 80, 20, 240, 80, 480, 160, 70, 40, 20, 220, 240, 180, 180].forEach(
    function (width, i) {
      ui.setColumnWidth(i + 1, width);
    }
  );
  ui.hideColumns(COLUMN_ROW_ID);
  ui.setFrozenRows(HEADER_ROW);
  ui.getRange('F:H').setWrap(true);
  ui.getRange('A:P').setVerticalAlignment('top');

  withStore(function (store) {
    renderAll_(store);
  });
  ensureToken_();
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
