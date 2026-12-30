/**
 * OnEdit.js — machine B input path: the input box and the "Ghi chú" column.
 * Every other edit is ignored (the next render restores derived cells).
 */

function onEdit(e) {
  if (!e || !e.range || !e.source) return;
  const sheet = e.range.getSheet();
  if (sheet.getName() !== UI_SHEET) return;
  const row = e.range.getRow();
  const column = e.range.getColumn();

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

    submitCommand_(store, text, readTemplates_(sheet));
    renderAll_(e.source, store);
  });
  // Cleared only after the command is stored, so nothing typed is ever lost.
  e.range.clearContent();
}

function onNote_(e, sheet) {
  const first = e.range.getRow();
  const count = e.range.getNumRows();
  withStore(e.source, function (store) {
    for (let row = first; row < first + count; row++) {
      const rowId = String(sheet.getRange(row, COLUMN_ROW_ID).getValue());
      const command = rowId ? store.find('command', 'row_id', rowId) : null;
      if (!command) continue;
      const value = String(sheet.getRange(row, COLUMN_NOTE).getValue());
      // Continuation lines of a long reply have no status: append their note.
      const isFirstLine = String(sheet.getRange(row, COLUMN_STATUS).getValue()) !== '';
      const note = isFirstLine ? value : (command.note + ' ' + value).trim();
      store.set(command, { note: note });
    }
    renderAll_(e.source, store);
  });
}
