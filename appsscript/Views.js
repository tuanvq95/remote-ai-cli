/**
 * Views.js — the single visible sheet (main.md §3), three regions:
 *   A:D pickers + session list | F:J input box + history | M:Q commands
 * Rows 1-4 are frozen.
 *
 * Views are derived from _data. The sample command table (M5 down) belongs to
 * the user, so rendering never writes there.
 */

const UI_SHEET = 'Điều khiển';
const INPUT_ROW = 2;
const PROJECT_ROW = 1;
const SESSION_ROW = 2;
const HINT_ROW = 3;
const HEADER_ROW = 4;
const FIRST_DATA_ROW = 5;
const COLUMN_PICKER = 2; // B
const COLUMN_CONTENT = 6; // F
const COLUMN_STATUS = 7; // G
const COLUMN_NOTE = 9; // I
const COLUMN_ROW_ID = 11; // K (hidden)
const COLUMN_RIGHT = 13; // M
const SAMPLE_HEADER_ROW = 6;
const COLUMN_QUICK_SAMPLES = 17; // Q

const ALL_PROJECTS = 'Tất cả';
const HISTORY_LIMIT = 9;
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
  if (!sheet) return templates;
  const last = sheet.getLastRow();
  if (last <= SAMPLE_HEADER_ROW) return templates;
  sheet
    .getRange(SAMPLE_HEADER_ROW + 1, COLUMN_RIGHT, last - SAMPLE_HEADER_ROW, 4)
    .getValues()
    .forEach(function (row) {
      const name = String(row[0]).trim();
      if (name.charAt(0) !== '/' || CONTROL_COMMANDS.has(name)) return;
      templates[name] = {
        description: String(row[1]),
        claude: String(row[2]),
        codex: String(row[3]),
      };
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

/** Sessions of the chosen project. `number` is what /open takes: it counts all
 *  sessions, so filtering never renumbers them. */
function visibleSessions_(store, project) {
  return store
    .ofKind('session')
    .map(function (s, i) {
      return { row: s, number: i + 1 };
    })
    .filter(function (s) {
      return !project || s.row.project_id === project;
    });
}

function sessionLabel_(session) {
  const s = session.row;
  return session.number + ' · ' + (s.title || s.session_id.slice(0, 8)) + ' · ' + s.provider;
}

/** The project filter follows the open session, however it was opened. */
function alignProjectFilter_(store, open) {
  let project = getSelectedProject_();
  if (!project) return '';
  const session = open ? store.find('session', 'session_id', open) : null;
  if (session) project = session.project_id;
  // Removed from the AI server's config, or a /new that named no real project.
  if (!store.find('project', 'project_id', project)) project = '';
  setSelectedProject_(project);
  return project;
}

function renderAll_(spreadsheet, store) {
  const sheet = spreadsheet.getSheetByName(UI_SHEET);
  if (!sheet) return;
  const open = getOpenSession_();
  const project = alignProjectFilter_(store, open);
  renderPickers_(sheet, store, open, project);
  renderHeader_(sheet, store, open);
  renderSessions_(sheet, store, open, project);
  renderHistory_(sheet, store, open);
  renderQuickSamples_(sheet);
}

function setPicker_(sheet, row, choices, value) {
  const range = sheet.getRange(row, COLUMN_PICKER);
  range.clearDataValidations();
  // Plain-text cell (Setup.js), and neither an id nor a label can start a formula:
  // a leading ' could stay visible here.
  range.setValue(String(value));
  if (!choices.length) return;
  range.setDataValidation(
    SpreadsheetApp.newDataValidation()
      .requireValueInList(choices.slice(-500), true) // Sheets' limit; newest kept
      // A strict rule makes Sheets block the edit with a popup before onEdit
      // runs. onPick_ checks every choice itself and redraws the unusable ones.
      .setAllowInvalid(true)
      .build()
  );
}

function renderPickers_(sheet, store, open, project) {
  const projects = store.ofKind('project').map(function (p) {
    return p.project_id;
  });
  setPicker_(sheet, PROJECT_ROW, [ALL_PROJECTS].concat(projects), project || ALL_PROJECTS);

  const sessions = visibleSessions_(store, project);
  const current = sessions.filter(function (s) {
    return s.row.session_id === open;
  })[0];
  setPicker_(sheet, SESSION_ROW, sessions.map(sessionLabel_), current ? sessionLabel_(current) : '');
}

/** Names of the first sample commands, under "MẪU" in the frozen rows. */
function renderQuickSamples_(sheet) {
  const names = Object.keys(readTemplates_(sheet));
  const rows = [0, 1, 2].map(function (i) {
    return [safeText(names[i] || '')];
  });
  sheet.getRange(2, COLUMN_QUICK_SAMPLES, rows.length, 1).setValues(rows);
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
  parts.push('Giờ AI Server: ' + (formatTime_(beat) || 'chưa kết nối'));
  sheet.getRange(1, COLUMN_CONTENT).setValue(safeText(parts.join('  |  ')));

  // Show the oldest pending request and keep its details outside the history.
  const pending = session
    ? store.ofKind('approval').filter(function (approval) {
        return approval.session_id === open && approval.status === 'PENDING';
      })
    : [];
  const cell = sheet.getRange(HINT_ROW, COLUMN_CONTENT);
  const approval = pending[0];
  if (!approval) {
    cell.setValue('').setNote(null);
    return;
  }
  const id = approval.approval_id;
  const count = pending.length > 1 ? ' (' + pending.length + ')' : '';
  const hint = 'Chờ duyệt' + count + ' · Mã ' + id +
    ' · Xem ghi chú F3, nhập /ok hoặc /no kèm mã vào F2 · ' + shortRequest_(approval.detail);
  cell.setValue(safeText(hint)).setNote(
    'Yêu cầu ' + id + '\n\n' + approval.detail + '\n\n' +
    'Nhập vào F2:\n/ok ' + id + '\n/no ' + id + '\nCó thể thêm lý do sau mã khi từ chối.'
  );
}

/** One line of a request. Anything left out is announced, never silently. */
function shortRequest_(detail) {
  const lines = String(detail).split('\n');
  const head = lines[0].slice(0, 120);
  const cut = lines.length > 1 || lines[0].length > head.length;
  if (!cut) return head;
  const more = lines.length > 1 ? ', thêm ' + (lines.length - 1) + ' dòng' : '';
  return head + ' … (CÒN NỮA' + more + ': đọc đủ trong ghi chú ô F3)';
}

function renderSessions_(sheet, store, open, project) {
  const rows = visibleSessions_(store, project).map(function (session) {
    const s = session.row;
    return [
      (s.session_id === open ? '> ' : '') + session.number,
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
  const commands = store.ofKind('command').filter(function (c) {
    return c.session_id === open;
  });
  commands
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
  const hidden = commands.length - HISTORY_LIMIT;
  if (hidden > 0) {
    rows.push(['… còn ' + hidden + ' lệnh cũ hơn đã ẩn', '', '', '', '', ''].map(safeText));
  }
  resetOnSwitch_(sheet, open);
  writeRegion_(sheet, COLUMN_CONTENT, 6, rows);
}

/** Another session: nothing of the previous one may remain, formats included. */
function resetOnSwitch_(sheet, open) {
  const props = PropertiesService.getScriptProperties();
  if (props.getProperty('rendered_session') === open) return;
  const count = sheet.getMaxRows() - FIRST_DATA_ROW + 1;
  const region = sheet.getRange(FIRST_DATA_ROW, COLUMN_CONTENT, count, 6);
  region.clearFormat();
  region.setVerticalAlignment('top');
  sheet.getRange(FIRST_DATA_ROW, COLUMN_CONTENT, count, 3).setWrap(true);
  props.setProperty('rendered_session', open);
}
