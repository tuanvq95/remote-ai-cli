/**
 * Config.js — constants and small helpers shared by the whole Apps Script project.
 * Pure functions only: no SpreadsheetApp/PropertiesService use, so the logic
 * can be unit-tested in Node (see appsscript/tests/).
 */

// --- Sheet names ------------------------------------------------------------

const DATA_SHEET = '_data'; // hidden: single source of truth for the UI
const SPREADSHEET_ID_PROPERTY = 'SPREADSHEET_ID';
const REV_PROPERTY = 'rev'; // number of the last save (DataStore.js)

// One wide sheet, one row per record; columns reused per kind (see DataStore).
const MAIN_HEADERS = [
  'row_id', 'session_id', 'command_id', 'kind', 'user', 'content',
  'status', 'approval_id', 'note', 'ts', 'provider', 'title',
  'detail', 'decided_by', 'decided_at', 'claimed_by', 'claimed_at',
  'finished_at', 'error', 'project_id', 'updated_at', 'provider_session_id',
  'reply', 'mode', 'rev',
];

// Column indexes in MAIN_HEADERS (0-based).
const COL = {
  ROW_ID: 0, SESSION_ID: 1, COMMAND_ID: 2, KIND: 3, USER: 4, CONTENT: 5,
  STATUS: 6, APPROVAL_ID: 7, NOTE: 8, TS: 9, PROVIDER: 10, TITLE: 11,
  DETAIL: 12, DECIDED_BY: 13, DECIDED_AT: 14, CLAIMED_BY: 15, CLAIMED_AT: 16,
  FINISHED_AT: 17, ERROR: 18, PROJECT_ID: 19, UPDATED_AT: 20,
  PROVIDER_SESSION_ID: 21, REPLY: 22, MODE: 23, REV: 24,
};

// --- Text safety (formula injection, main.md §3.4/§5) ------------------------

const MAX_TEXT_CHARS = 45000; // a cell holds 50k
const TOO_LONG = 'Tin quá dài (tối đa 45.000 ký tự)';

/**
 * Escape a cell value so Sheets stores it exactly as given. The leading '
 * marks plain text: no formulas, and no "50%" -> 0.5 or "1/2" -> date.
 */
function safeText(value) {
  let s = String(value === null || value === undefined ? '' : value);
  // Cells cap at 50k chars; truncate defensively (chunking lives in the agent).
  if (s.length > MAX_TEXT_CHARS) s = s.slice(0, MAX_TEXT_CHARS);
  return s === '' ? '' : "'" + s;
}

// --- Command parsing (typed input, main.md §3) --------------------------------

const CONTROL_COMMANDS = new Set([
  '/help', '/projects', '/new', '/open', '/status', '/stop',
  '/end', '/delete', '/resume', '/mode', '/ok', '/no',
  '/clear', '/compact', '/context', '/model',
]);

/**
 * Parse one user-typed cell value.
 * @return {{kind: 'prompt'|'control', name: string, args: string, raw: string}|null}
 */
function parseCommand(text) {
  const raw = String(text === null || text === undefined ? '' : text).trim();
  if (!raw) return null;
  if (!raw.startsWith('/')) return { kind: 'prompt', name: '', args: raw, raw };
  const m = raw.match(/^(\S+)\s*([\s\S]*)$/);
  const name = m[1];
  const args = m[2] || '';
  if (!CONTROL_COMMANDS.has(name)) return { kind: 'unknown', name, args, raw };
  return { kind: 'control', name, args, raw };
}

// --- Misc ----------------------------------------------------------------------

/** Simple stable id (row-scoped): used when a real UUID is not available. */
function simpleId(prefix) {
  return prefix + '-' + Date.now().toString(36) + '-' + Math.floor(Math.random() * 1e6).toString(36);
}
