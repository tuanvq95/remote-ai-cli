/**
 * DataStore.js — the single reader/writer layer over the hidden _data sheet.
 *
 * - withStore() takes the script lock ONCE, reads the table, lets the caller
 *   mutate rows in memory, then writes back once. No nested locking, so the
 *   lock can never be released halfway through a request.
 * - Rows are addressed by row_id, never by row number.
 * - Every cell is escaped on write (formula-injection guard).
 */

function getDataSheet(spreadsheet) {
  let sheet = spreadsheet.getSheetByName(DATA_SHEET);
  if (!sheet) {
    sheet = spreadsheet.insertSheet(DATA_SHEET);
    sheet.appendRow(MAIN_HEADERS.slice());
  }
  return sheet;
}

/** Grow the grid before writing: getRange() throws past the last row. */
function ensureRows_(sheet, needed) {
  const max = sheet.getMaxRows();
  if (needed > max) sheet.insertRowsAfter(max, needed - max);
}

function cellToString_(value) {
  if (value === null || value === undefined) return '';
  // Sheets may auto-convert ISO strings into Date objects.
  if (Object.prototype.toString.call(value) === '[object Date]') return value.toISOString();
  return String(value);
}

function loadStore_(sheet) {
  const rows = sheet
    .getDataRange()
    .getValues()
    .slice(1)
    .map(function (values) {
      const row = {};
      MAIN_HEADERS.forEach(function (h, j) {
        row[h] = cellToString_(values[j]);
      });
      return row;
    })
    .filter(function (row) {
      return row.row_id !== '' || row.kind !== '';
    });

  return {
    rows: rows,
    dirty: false,
    ofKind: function (kind) {
      return this.rows.filter(function (r) {
        return r.kind === kind;
      });
    },
    find: function (kind, column, value) {
      return (
        this.ofKind(kind).filter(function (r) {
          return r[column] === String(value);
        })[0] || null
      );
    },
    add: function (record) {
      const row = {};
      MAIN_HEADERS.forEach(function (h) {
        row[h] = cellToString_(record[h]);
      });
      if (!row.row_id) row.row_id = simpleId('r');
      this.rows.push(row);
      this.dirty = true;
      return row;
    },
    set: function (row, fields) {
      Object.keys(fields).forEach(function (k) {
        const value = cellToString_(fields[k]);
        if (row[k] !== value) {
          row[k] = value;
          this.dirty = true;
        }
      }, this);
    },
    removeWhere: function (predicate) {
      const before = this.rows.length;
      this.rows = this.rows.filter(function (r) {
        return !predicate(r);
      });
      if (this.rows.length !== before) this.dirty = true;
    },
  };
}

function saveStore_(sheet, store) {
  const table = [MAIN_HEADERS.slice()].concat(
    store.rows.map(function (row) {
      return MAIN_HEADERS.map(function (h) {
        return safeText(row[h]);
      });
    })
  );
  ensureRows_(sheet, table.length);
  sheet.clearContents();
  sheet.getRange(1, 1, table.length, MAIN_HEADERS.length).setValues(table);
}

/** Run fn(store) under the script lock and persist any change it made. */
function withStore(spreadsheet, fn) {
  const lock = LockService.getScriptLock();
  lock.waitLock(20000);
  try {
    const sheet = getDataSheet(spreadsheet);
    const store = loadStore_(sheet);
    const result = fn(store);
    if (store.dirty) saveStore_(sheet, store);
    return result;
  } finally {
    lock.releaseLock();
  }
}

// --- Project filter (the "Dự án" picker; empty = all) --------------------------

function getSelectedProject_() {
  return PropertiesService.getScriptProperties().getProperty('selected_project') || '';
}

function setSelectedProject_(projectId) {
  PropertiesService.getScriptProperties().setProperty('selected_project', String(projectId || ''));
}

// --- Open session (which session the single input box targets) ----------------

function getOpenSession_() {
  return PropertiesService.getScriptProperties().getProperty('open_session') || '';
}

function setOpenSession_(sessionId) {
  PropertiesService.getScriptProperties().setProperty('open_session', String(sessionId || ''));
}
