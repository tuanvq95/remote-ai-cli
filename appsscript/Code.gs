/**
 * Remote AI Controller — Apps Script backend (machine B side).
 *
 * Sprint 1 scope: bootstrap sheet structure + verify agent connection.
 * Full sidebar (M09) comes in Sprint 5.
 */

const SHEETS = [
  { name: 'HOSTS', headers: ['host_id', 'name', 'status', 'last_heartbeat', 'agent_version', 'registered_at'] },
  { name: 'PROJECTS', headers: ['project_id', 'host_id', 'name', 'working_dir', 'allowed'] },
  { name: 'SESSIONS', headers: ['session_id', 'host_id', 'project_id', 'provider', 'status', 'title', 'provider_session_id', 'created_at', 'updated_at'] },
  { name: 'COMMANDS', headers: ['command_id', 'created_at', 'host_id', 'session_id', 'action', 'payload', 'status', 'claimed_by', 'claimed_at', 'finished_at', 'error'] },
  { name: 'OUTPUT', headers: ['event_id', 'seq', 'host_id', 'session_id', 'stream', 'chunk', 'ts', 'synced'] },
  { name: 'APPROVALS', headers: ['approval_id', 'created_at', 'host_id', 'session_id', 'command_id', 'action', 'detail', 'status', 'decided_by', 'decided_at'] },
  { name: 'CONFIG', headers: ['key', 'value', 'updated_at'] },
];

/** Create all sheets with header rows. Run once after creating the spreadsheet. */
function bootstrapSheets() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  SHEETS.forEach(function (def) {
    let sheet = ss.getSheetByName(def.name);
    if (!sheet) {
      sheet = ss.insertSheet(def.name);
    }
    sheet.getRange(1, 1, 1, def.headers.length).setValues([def.headers]);
    sheet.getRange(1, 1, 1, def.headers.length).setFontWeight('bold');
    sheet.setFrozenRows(1);
  });
  SpreadsheetApp.getActive().toast('Sheets bootstrapped.', 'RAI', 3);
}

/** Menu entry so machine B operator can bootstrap with one click. */
function onOpen() {
  SpreadsheetApp.getUi()
    .createMenu('Remote AI')
    .addItem('Bootstrap sheets', 'bootstrapSheets')
    .addToUi();
}

/**
 * Machine B helper: enqueue a command for the agent to pick up.
 * Used for Sprint 1 testing before the sidebar exists.
 *
 * @param {string} hostId  target host, e.g. "host-a1"
 * @param {string} action  PING | SEND_PROMPT | INTERRUPT | TERMINATE | CREATE_SESSION
 * @param {string} payloadJson  JSON string, e.g. '{"prompt":"hello"}'
 * @param {string} sessionId  optional session id (empty for host-level commands)
 * @return {string} the generated command_id
 */
function enqueueCommand(hostId, action, payloadJson, sessionId) {
  var commandId = Utilities.getUuid();
  var now = new Date().toISOString();
  var ss = SpreadsheetApp.getActiveSpreadsheet();
  var sheet = ss.getSheetByName('COMMANDS');
  sheet.appendRow([
    commandId,
    now,
    hostId,
    sessionId || '',
    action,
    payloadJson || '{}',
    'PENDING',
    '', '', '', '',
  ]);
  return commandId;
}