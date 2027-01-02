/**
 * DataStore.js — the single reader/writer layer over the hidden _data sheet.
 *
 * - withStore() takes the script lock ONCE, reads the table, lets the caller
 *   mutate rows in memory, then writes back once. No nested locking, so the
 *   lock can never be released halfway through a request.
 * - Rows are addressed by row_id, never by row number.
 * - Every cell is escaped on write (formula-injection guard).
 * - Every save takes the next number ("rev") and stamps it on the rows it wrote,
 *   so the client can ask for "what changed since" (ClientApi.js).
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

function ensureColumns_(sheet, needed) {
  const max = sheet.getMaxColumns();
  if (needed > max) sheet.insertColumnsAfter(max, needed - max);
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
    changed: new Set(),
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
      this.changed.add(row);
      this.dirty = true;
      return row;
    },
    set: function (row, fields) {
      Object.keys(fields).forEach(function (k) {
        const value = cellToString_(fields[k]);
        if (row[k] !== value) {
          row[k] = value;
          this.changed.add(row);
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
  ensureColumns_(sheet, MAIN_HEADERS.length);
  // Before clearing: a range that does not exist must not cost the history.
  const range = sheet.getRange(1, 1, table.length, MAIN_HEADERS.length);
  sheet.clearContents();
  range.setValues(table);
}

/** The number of the last save. A sheet never saved by this version counts as 1,
 *  so a client that has read it once can already ask for changes only. */
function toRev_(value) {
  return Math.max(1, Math.floor(Number(value)) || 0);
}

/** Also above every number on the rows: Script Properties may have been reset. */
function nextRev_(store) {
  const last = PropertiesService.getScriptProperties().getProperty(REV_PROPERTY);
  return (
    store.rows.reduce(function (max, row) {
      return Math.max(max, Number(row.rev) || 0);
    }, toRev_(last)) + 1
  );
}

/** Run fn(store) under the script lock and persist any change it made. */
function withStore(spreadsheet, fn) {
  const lock = LockService.getScriptLock();
  lock.waitLock(20000);
  try {
    const sheet = getDataSheet(spreadsheet);
    const store = loadStore_(sheet);
    const result = fn(store);
    if (store.dirty) {
      const rev = nextRev_(store);
      store.changed.forEach(function (row) {
        row.rev = String(rev);
      });
      saveStore_(sheet, store);
      // Published last: whoever reads the new number must find the new rows.
      SpreadsheetApp.flush();
      PropertiesService.getScriptProperties().setProperty(REV_PROPERTY, String(rev));
    }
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
