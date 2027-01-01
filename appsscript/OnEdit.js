/**
 * OnEdit.js — machine B input path: the two pickers, the input box and the
 * "Ghi chú" column.
 * Every other edit is ignored (the next render restores derived cells).
 */

function onEdit(e) {
  if (!e || !e.range || !e.source) return;
  const sheet = e.range.getSheet();
  if (sheet.getName() !== UI_SHEET) return;
  const row = e.range.getRow();
  const column = e.range.getColumn();

  if (row <= SESSION_ROW && column < COLUMN_CONTENT - 1) return onPick_(e, sheet);
  if (row === INPUT_ROW && column === COLUMN_CONTENT) return onInput_(e, sheet);
  if (row >= FIRST_DATA_ROW && column === COLUMN_NOTE) return onNote_(e, sheet);
}

function onInput_(e, sheet) {
  const value = e.value !== undefined && e.value !== null ? e.value : e.range.getValue();
  const text = String(value === null || value === undefined ? '' : value).trim();
  if (!text) return;

  withStore(e.source, function (store) {
    // Apps Script can fire twice for one edit: drop an identical line only
    // within a 2s window, so repeating "/ok" later still works.
    const props = PropertiesService.getScriptProperties();
    const now = Date.now();
    const last = JSON.parse(props.getProperty('last_input') || '{}');
    if (last.text === text && now - last.at < 2000) return;
    props.setProperty('last_input', JSON.stringify({ text: text, at: now }));

    submitCommand_(store, text, readTemplates_(sheet), {
      openSession: getOpenSession_(),
      shownApproval: props.getProperty('shown_approval') || '',
    });
    renderAll_(e.source, store);
  });
  // Cleared only after the command is stored, so nothing typed is ever lost.
  e.range.clearContent();
  if (text.indexOf('/open') === 0) focusInput_(sheet);
}

function focusInput_(sheet) {
  sheet.getRange(INPUT_ROW, COLUMN_CONTENT).activate();
}

/** A choice in B1/B2. Anything unusable (deleted, pasted) is just redrawn. */
function onPick_(e, sheet) {
  const row = e.range.getRow();
  const picked = e.range.getColumn() === COLUMN_PICKER ? String(e.value || '').trim() : '';
  withStore(e.source, function (store) {
    if (picked && row === PROJECT_ROW) pickProject_(store, picked);
    if (picked && row === SESSION_ROW) pickSession_(store, picked);
    renderAll_(e.source, store);
  });
  focusInput_(sheet);
}

/** Choosing a project opens its most recently used session, if it has one. */
function pickProject_(store, picked) {
  if (picked === ALL_PROJECTS) return setSelectedProject_('');
  if (!store.find('project', 'project_id', picked)) return;
  setSelectedProject_(picked);
  const used = {};
  store.ofKind('command').forEach(function (c) {
    if (c.ts > (used[c.session_id] || '')) used[c.session_id] = c.ts;
  });
  const lastUse = function (s) {
    return used[s.row.session_id] || s.row.ts;
  };
  const latest = visibleSessions_(store, picked).sort(function (a, b) {
    return lastUse(a) < lastUse(b) ? 1 : lastUse(a) > lastUse(b) ? -1 : b.number - a.number;
  })[0];
  setOpenSession_(latest ? latest.row.session_id : '');
}

function pickSession_(store, picked) {
  const number = parseInt(picked, 10);
  const target = visibleSessions_(store, getSelectedProject_()).filter(function (s) {
    return s.number === number;
  })[0];
  if (target) setOpenSession_(target.row.session_id);
}

function onNote_(e, sheet) {
  const first = e.range.getRow();
  const count = e.range.getNumRows();
  // Read before waiting for the lock: a sync holding it redraws the history,
  // which would move another command (and its note) onto these rows.
  const edits = [];
  for (let row = first; row < first + count; row++) {
    edits.push({
      rowId: String(sheet.getRange(row, COLUMN_ROW_ID).getValue()),
      value: String(sheet.getRange(row, COLUMN_NOTE).getValue()),
      // Continuation lines of a long reply have no status.
      isFirstLine: String(sheet.getRange(row, COLUMN_STATUS).getValue()) !== '',
    });
  }
  withStore(e.source, function (store) {
    edits.forEach(function (edit) {
      const command = edit.rowId ? store.find('command', 'row_id', edit.rowId) : null;
      if (!command) return;
      const note = edit.isFirstLine ? edit.value : (command.note + ' ' + edit.value).trim();
      store.set(command, { note: note });
    });
    renderAll_(e.source, store);
  });
}
