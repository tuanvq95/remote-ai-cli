/**
 * Views.js — the single visible sheet (main.md §3), three regions:
 *   A:D session list | F:J input box + history of the open session | M:P help
 *
 * Views are derived from _data. The right region is written once by setup and
 * belongs to the user (sample commands), so rendering never touches it.
 */

const UI_SHEET = 'Điều khiển';
const INPUT_ROW = 2;
const HEADER_ROW = 3;
const FIRST_DATA_ROW = 4;
const COLUMN_CONTENT = 6; // F
const COLUMN_STATUS = 7; // G
const COLUMN_NOTE = 9; // I
const COLUMN_ROW_ID = 11; // K (hidden)
const COLUMN_RIGHT = 13; // M
const SAMPLE_HEADER_ROW = 18;

const HISTORY_LIMIT = 50;
const REPLY_LINE_CHARS = 1000;

const SESSION_STATUS_LABELS = {
  CREATING: 'đang tạo',
  IDLE: 'rảnh',
  RUNNING: 'chạy',
  PENDING_APPROVAL: 'chờ duyệt',
  ERROR: 'lỗi',
  CLOSED: 'đóng',
};

const COMMAND_STATUS_LABELS = {
  PENDING: 'chờ',
  CLAIMED: 'đang chạy',
  RUNNING: 'đang chạy',
  DONE: 'xong',
  FAILED: 'lỗi',
};

/** Split a long reply into rows, preferring line breaks. */
function splitReply(text, limit) {
  const parts = [];
  let rest = String(text || '');
  while (rest.length > limit) {
    let cut = rest.lastIndexOf('\n', limit);
    if (cut <= 0) cut = limit;
    parts.push(rest.slice(0, cut));
    rest = rest.slice(cut).replace(/^\n/, '');
  }
  parts.push(rest);
  return parts;
}

function formatTime_(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (isNaN(d.getTime())) return '';
  const pad = function (n) {
    return (n < 10 ? '0' : '') + n;
  };
  return pad(d.getHours()) + ':' + pad(d.getMinutes()) + ':' + pad(d.getSeconds());
}

/** Sample commands the user keeps in the right region: name -> templates. */
function readTemplates_(sheet) {
  const templates = {};
  const last = sheet.getLastRow();
  if (last <= SAMPLE_HEADER_ROW) return templates;
  sheet
    .getRange(SAMPLE_HEADER_ROW + 1, COLUMN_RIGHT, last - SAMPLE_HEADER_ROW, 4)
    .getValues()
    .forEach(function (row) {
      const name = String(row[0]).trim();
      if (name.charAt(0) !== '/' || CONTROL_COMMANDS.has(name)) return;
      templates[name] = { claude: String(row[2]), codex: String(row[3]) };
    });
  return templates;
}

function writeRegion_(sheet, column, width, rows) {
  ensureRows_(sheet, FIRST_DATA_ROW + rows.length);
  sheet
    .getRange(FIRST_DATA_ROW, column, sheet.getMaxRows() - FIRST_DATA_ROW + 1, width)
    .clearContent();
  if (rows.length) sheet.getRange(FIRST_DATA_ROW, column, rows.length, width).setValues(rows);
}

function renderAll_(spreadsheet, store) {
  const sheet = spreadsheet.getSheetByName(UI_SHEET);
  if (!sheet) return;
  const open = getOpenSession_();
  renderHeader_(sheet, store, open);
  renderSessions_(sheet, store, open);
  renderHistory_(sheet, store, open);
}

function renderHeader_(sheet, store, open) {
  const session = open ? store.find('session', 'session_id', open) : null;
  const beat = PropertiesService.getScriptProperties().getProperty('cfg_last_heartbeat');
  const parts = session
    ? [
        'Session: ' + (session.title || session.session_id.slice(0, 8)),
        'Dự án: ' + session.project_id,
        'Loại: ' + session.provider,
        'Chế độ: ' + (session.mode || 'mặc định'),
      ]
    : ['Chưa mở session'];
  const hasPendingApproval = session && store.ofKind('approval').some(function (approval) {
    return approval.session_id === open && approval.status === 'PENDING';
  });
  if (hasPendingApproval) {
    parts.unshift('Chờ duyệt. Xem yêu cầu ở cột Trả lời rồi nhập /ok hoặc /no vào F2.');
  }
  parts.push('Giờ máy A: ' + (formatTime_(beat) || 'chưa kết nối'));
  sheet.getRange(1, COLUMN_CONTENT).setValue(safeText(parts.join('  |  ')));
}

function renderSessions_(sheet, store, open) {
  const rows = store.ofKind('session').map(function (s, i) {
    return [
      (s.session_id === open ? '> ' : '') + (i + 1),
      s.title || s.session_id.slice(0, 8),
      s.provider,
      SESSION_STATUS_LABELS[s.status] || s.status,
    ].map(safeText);
  });
  writeRegion_(sheet, 1, 4, rows);
}

function renderHistory_(sheet, store, open) {
  const replies = {};
  store.ofKind('output').forEach(function (o) {
    if (!o.command_id) return;
    if (!replies[o.command_id]) replies[o.command_id] = [];
    replies[o.command_id].push(o.content);
  });
  const rows = [];
  store
    .ofKind('command')
    .filter(function (c) {
      return c.session_id === open;
    })
    .slice(-HISTORY_LIMIT)
    .reverse() // newest first
    .forEach(function (c) {
      const reply = (replies[c.row_id] || []).concat(c.reply ? [c.reply] : []).join('\n');
      splitReply(reply, REPLY_LINE_CHARS).forEach(function (line, i) {
        const first = i === 0;
        rows.push(
          [
            first ? c.title || c.content : '',
            first ? COMMAND_STATUS_LABELS[c.status] || c.status : '',
            line,
            first ? c.note : '',
            first ? formatTime_(c.ts) : '',
            c.row_id,
          ].map(safeText)
        );
      });
    });
  writeRegion_(sheet, COLUMN_CONTENT, 6, rows);
}
