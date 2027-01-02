/**
 * Runs the real Apps Script sources against an in-memory spreadsheet so pytest
 * can drive the sheet <-> agent contract. One JSON request per stdin line.
 */
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { createInterface } from 'node:readline';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';

const src = join(dirname(fileURLToPath(import.meta.url)), '..', 'appsscript');

function makeSheet(name) {
  const cells = [];
  const rules = new Map();
  const notes = new Map();
  let maxRows = 100;
  let maxColumns = 26;
  const read = (r, c) => (cells[r - 1] && cells[r - 1][c - 1]) ?? '';
  const write = (r, c, v) => {
    if (r > maxRows) throw new Error('row out of range');
    // Like Sheets: a leading ' means plain text, anything else may be converted.
    if (name === '_data') unflushed = true;
    let stored = v;
    if (typeof v === 'string') {
      if (v.startsWith("'")) stored = v.slice(1);
      else if (/^\d+(\.\d+)?%$/.test(v)) stored = parseFloat(v) / 100;
      else if (/^\d+[/-]\d+$/.test(v)) stored = new Date(0);
    }
    (cells[r - 1] ??= [])[c - 1] = stored;
  };
  const lastRow = () => {
    for (let i = cells.length; i > 0; i--) {
      if ((cells[i - 1] ?? []).some((v) => v !== undefined && v !== '')) return i;
    }
    return 0;
  };
  const range = (row, col, nr = 1, nc = 1) => {
    if (col + nc - 1 > maxColumns) throw new Error('column out of range');
    const self = {
      getRow: () => row,
      getColumn: () => col,
      getNumRows: () => nr,
      getSheet: () => sheet,
      getValue: () => read(row, col),
      getNote: () => notes.get(`${row},${col}`) ?? '',
      getValues: () =>
        Array.from({ length: nr }, (_, i) => Array.from({ length: nc }, (_, j) => read(row + i, col + j))),
      setValue: (v) => {
        // Like Sheets: a strict rule refuses anything outside its list.
        const rule = rules.get(`${row},${col}`);
        const text = String(v).replace(/^'/, '');
        if (rule && !rule.allowInvalid && text !== '' && !rule.list.includes(text)) {
          throw new Error(`the data entered in ${row},${col} violates the data validation rules`);
        }
        write(row, col, v);
        return self;
      },
      setNote: (note) => {
        const cell = `${row},${col}`;
        if (note === null) notes.delete(cell);
        else notes.set(cell, note);
        return self;
      },
      setValues: (values) => {
        values.forEach((line, i) => line.forEach((v, j) => write(row + i, col + j, v)));
        return self;
      },
      setDataValidation: (rule) => (rules.set(`${row},${col}`, rule), self),
      clearDataValidations: () => (rules.delete(`${row},${col}`), self),
      activate: () => self,
      clearContent: () => {
        for (let i = 0; i < nr; i++) for (let j = 0; j < nc; j++) if (read(row + i, col + j) !== '') write(row + i, col + j, '');
        return self;
      },
    };
    for (const m of ['merge', 'setNumberFormat', 'setBorder', 'setWrap', 'setVerticalAlignment', 'breakApart', 'clearFormat']) self[m] = () => self;
    return self;
  };
  const sheet = {
    getName: () => name,
    getRange: (a, b, c, d) => (typeof a === 'string' ? range(2, 6) : range(a, b, c, d)),
    getDataRange: () => {
      const width = Math.max(1, ...Array.from(cells, (line) => (line ?? []).length));
      return range(1, 1, Math.max(1, lastRow()), width);
    },
    getLastRow: lastRow,
    getMaxRows: () => maxRows,
    insertRowsAfter: (_after, count) => (maxRows += count),
    appendRow: (line) => line.forEach((v, j) => write(lastRow() + (j ? 0 : 1), j + 1, v)),
    clearContents: () => (cells.length = 0),
    hideSheet: () => {},
    showSheet: () => {},
    showColumns: () => {},
    deleteRow: (row) => (cells.splice(row - 1, 1), (maxRows -= 1)),
    insertColumnBefore: (column) => cells.forEach((line) => line.splice(column - 1, 0, '')),
    getMaxColumns: () => maxColumns,
    insertColumnsAfter: (_after, count) => (maxColumns += count),
    deleteColumnsAfter: (count) => {
      cells.forEach((line) => line.splice(count));
      maxColumns = count;
    },
    hideColumns: () => {},
    setColumnWidth: () => {},
    setFrozenRows: (n) => (sheet.frozenRows = n),
    choices: (row, col) => rules.get(`${row},${col}`)?.list ?? [],
  };
  return sheet;
}

const sheets = {};
const props = {};
const spreadsheetId = 'fixture-spreadsheet';
let uuid = 0;
let opened = 0;
let unflushed = false; // _data cells written but maybe not visible to the next request
const spreadsheet = {
  getId: () => spreadsheetId,
  getSheetByName: (n) => sheets[n] ?? null,
  insertSheet: (n) => (sheets[n] = makeSheet(n)),
  deleteSheet: (s) => delete sheets[s.getName()],
};
let activeSpreadsheet = spreadsheet;
const ctx = vm.createContext({
  console: { error: (...a) => process.stderr.write(a.join(' ') + '\n') },
  Logger: { log: () => {} },
  Utilities: { getUuid: () => `0000-${++uuid}` },
  SpreadsheetApp: {
    getActiveSpreadsheet: () => activeSpreadsheet,
    newDataValidation: () => {
      const rule = { list: [], allowInvalid: true };
      const builder = {
        requireValueInList: (values) => ((rule.list = [...values]), builder),
        setAllowInvalid: (allow) => ((rule.allowInvalid = allow), builder),
        build: () => rule,
      };
      return builder;
    },
    flush: () => (unflushed = false),
    openById: (id) => {
      opened += 1;
      if (id !== spreadsheetId) throw new Error('unknown spreadsheet ID');
      return spreadsheet;
    },
  },
  PropertiesService: {
    getScriptProperties: () => ({
      getProperty: (k) => props[k] ?? null,
      getProperties: () => ({ ...props }),
      setProperty: (k, v) => {
        // A reader that sees the new number must also find the new rows.
        if (k === 'rev' && unflushed) throw new Error('rev published before the sheet');
        props[k] = String(v);
      },
    }),
  },
  LockService: { getScriptLock: () => ({ waitLock: () => {}, releaseLock: () => {} }) },
  ContentService: {
    createTextOutput: (s) => ({ setMimeType: () => ({ text: s }) }),
    MimeType: { JSON: 'json' },
  },
});
for (const file of ['Config', 'DataStore', 'Commands', 'OnEdit', 'Views', 'WebAppApi', 'ClientApi', 'Setup']) {
  vm.runInContext(readFileSync(join(src, `${file}.js`), 'utf8'), ctx, { filename: `${file}.js` });
}
ctx.setupRai();
// Web App requests have no active spreadsheet. Sheet edits carry their source.
activeSpreadsheet = null;
const ui = () => sheets['Điều khiển'];
const edit = (row, column, value, omitEventValue = false) => {
  const range = ui().getRange(row, column);
  range.setValue("'" + value); // the input box is formatted as plain text
  ctx.onEdit({ range, value: omitEventValue ? undefined : value, source: spreadsheet });
};

const handlers = {
  type: ({ text, repeat, omitEventValue }) => {
    if (!repeat) delete props.last_input; // the user waited before typing again
    edit(2, 6, text, omitEventValue);
  },
  note: ({ row, value }) => edit(row, 9, value),
  pick: ({ row, value }) => edit(row, 2, value),
  deleteRow: ({ row }) => void ui().deleteRow(row),
  insertColumn: ({ column }) => void ui().insertColumnBefore(column),
  addSheet: ({ name }) => void spreadsheet.insertSheet(name),
  cell: ({ row, column, value }) => {
    const range = ui().getRange(row, column);
    if (value !== undefined) range.setValue(value);
    return range.getValue();
  },
  post: ({ body }) =>
    JSON.parse(ctx.doPost({ postData: { contents: JSON.stringify({ ...body, token: props.AGENT_TOKEN }) } }).text),
  client: ({ body }) =>
    JSON.parse(ctx.doPost({ postData: { contents: JSON.stringify({ ...body, token: props.CLIENT_TOKEN }) } }).text),
  property: ({ name }) => props[name] ?? '',
  opened: () => opened,
  data: () => sheets._data.getDataRange().getValues(),
  narrow: ({ columns }) => void sheets._data.deleteColumnsAfter(columns),
  // A sheet filled by the version that had no "rev" column.
  forgetRev: () => {
    const last = sheets._data.getLastRow();
    sheets._data.getRange(1, 25, last, 1).clearContent();
    delete props.rev;
    unflushed = false;
  },
  view: () => {
    const last = Math.max(5, ui().getLastRow());
    const block = (col, width) =>
      ui().getRange(5, col, last - 4, width).getValues().filter((l) => l.some((v) => v !== ''));
    return {
      hint: ui().getRange(3, 6).getValue(),
      hintNote: ui().getRange(3, 6).getNote(),
      project: ui().getRange(1, 2).getValue(),
      session: ui().getRange(2, 2).getValue(),
      projectChoices: ui().choices(1, 2),
      sessionChoices: ui().choices(2, 2),
      commands: ui().getRange(1, 13, 4, 5).getValues(),
      samples: ui().getRange(5, 13, 8, 4).getValues().filter((l) => l.some((v) => v !== '')),
      frozenRows: ui().frozenRows,
      header: ui().getRange(1, 6).getValue(),
      input: ui().getRange(2, 6).getValue(),
      sessions: block(1, 4),
      history: block(6, 6),
      sheets: Object.keys(sheets).sort(),
    };
  },
};

createInterface({ input: process.stdin }).on('line', (line) => {
  let reply;
  try {
    const request = JSON.parse(line);
    reply = { ok: handlers[request.op](request) ?? null };
  } catch (err) {
    reply = { error: String(err.stack || err) };
  }
  process.stdout.write(JSON.stringify(reply) + '\n');
});
