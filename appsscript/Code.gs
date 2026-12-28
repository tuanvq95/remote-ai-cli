/**
 * Remote AI Controller — Apps Script backend (machine B side).
 *
 * Sprint 5 scope: Sidebar UI (M09) + output viewer (M10, server side).
 * The agent (machine A) owns all writes except appending PENDING commands.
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

function getSS() {
  return SpreadsheetApp.getActiveSpreadsheet();
}

/** Create all sheets with header rows. Run once after creating the spreadsheet. */
function bootstrapSheets() {
  const ss = getSS();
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
    .addSeparator()
    .addItem('Open Sidebar', 'showSidebar')
    .addToUi();
}

/** Open the control sidebar (M09). */
function showSidebar() {
  const html = HtmlService.createHtmlOutputFromFile('Sidebar')
    .setTitle('Remote AI Controller')
    .addMetaTag('viewport', 'width=device-width, initial-scale=1')
    .setXFrameOptionsMode(HtmlService.XFrameOptionsMode.DEFAULT);
  SpreadsheetApp.getUi().showSidebar(html);
}

/**
 * Machine B helper: enqueue a command for the agent to pick up.
 * @param {string} hostId  target host, e.g. "host-a1"
 * @param {string} action  PING | SEND_PROMPT | INTERRUPT | TERMINATE | CREATE_SESSION | CLOSE_SESSION
 * @param {string} payloadJson  JSON string, e.g. '{"prompt":"hello"}'
 * @param {string} sessionId  optional session id (empty for host-level commands)
 * @return {string} the generated command_id
 */
function enqueueCommand(hostId, action, payloadJson, sessionId) {
  const commandId = Utilities.getUuid();
  const now = new Date().toISOString();
  const sheet = getSS().getSheetByName('COMMANDS');
  sheet.appendRow([
    commandId, now, hostId, sessionId || '', action, payloadJson || '{}',
    'PENDING', '', '', '', '',
  ]);
  return commandId;
}

// ---------------------------------------------------------------------------
// Sidebar server API (called via google.script.run)
// ---------------------------------------------------------------------------

/** Full state snapshot for the sidebar: host, projects, sessions, last commands. */
function getDashboard() {
  const ss = getSS();
  const hostRows = readTable_('HOSTS');
  const projectRows = readTable_('PROJECTS');
  const sessionRows = readTable_('SESSIONS');
  const commandRows = readTable_('COMMANDS');

  const host = hostRows.length
    ? hostRows[0]
    : { host_id: '', name: '', status: 'OFFLINE', last_heartbeat: '' };
  const staleMs = 90 * 1000;
  const hb = host.last_heartbeat ? new Date(host.last_heartbeat).getTime() : 0;
  if (host.status === 'ONLINE' && (!hb || Date.now() - hb > staleMs)) {
    host.status = 'OFFLINE';
  }

  const lastCommands = commandRows.slice(-10).reverse();
  return {
    host: host,
    projects: projectRows.filter(function (p) { return p.allowed === true || p.allowed === 'TRUE'; }),
    allProjects: projectRows,
    sessions: sessionRows.filter(function (s) { return s.status !== 'CLOSED'; }),
    allSessions: sessionRows,
    lastCommands: lastCommands,
    serverTime: new Date().toISOString(),
  };
}

/** Read sheet into array of objects using row 1 as headers. */
function readTable_(name) {
  const sheet = getSS().getSheetByName(name);
  if (!sheet) return [];
  const values = sheet.getDataRange().getValues();
  if (values.length < 2) return [];
  const headers = values[0];
  return values.slice(1).map(function (row) {
    const obj = {};
    headers.forEach(function (h, i) {
      let v = row[i];
      if (v instanceof Date) v = v.toISOString();
      obj[h] = v === null || v === undefined ? '' : String(v);
    });
    return obj;
  }).filter(function (obj) {
    // drop empty rows
    return Object.values(obj).some(function (v) { return v !== ''; });
  });
}

/**
 * Incremental output fetch (M10): events for a session after a given seq.
 * @param {string} sessionId
 * @param {number} afterSeq  return only seq > afterSeq (0 = from start)
 * @param {number} limit  max events (default 200)
 */
function getOutput(sessionId, afterSeq, limit) {
  const rows = readTable_('OUTPUT');
  const limitN = limit || 200;
  const events = rows
    .filter(function (r) { return r.session_id === sessionId; })
    .filter(function (r) { return Number(r.seq) > Number(afterSeq || 0); })
    .sort(function (a, b) { return Number(a.seq) - Number(b.seq); })
    .slice(-limitN)
    .map(function (r) {
      return { seq: Number(r.seq), stream: r.stream, chunk: r.chunk, ts: r.ts };
    });
  return events;
}

/** Sidebar action: create a session. */
function sidebarCreateSession(hostId, projectId, provider, title) {
  const payload = JSON.stringify({ provider: provider, project_id: projectId, title: title || '' });
  return enqueueCommand(hostId, 'CREATE_SESSION', payload, '');
}

/** Sidebar action: send a prompt to a session. */
function sidebarSendPrompt(hostId, sessionId, prompt) {
  if (!sessionId) throw new Error('Chưa chọn session');
  if (!prompt || !prompt.trim()) throw new Error('Prompt trống');
  return enqueueCommand(hostId, 'SEND_PROMPT', JSON.stringify({ prompt: prompt }), sessionId);
}

/** Sidebar action: interrupt the running turn (process stays alive). */
function sidebarInterrupt(hostId, sessionId) {
  if (!sessionId) throw new Error('Chưa chọn session');
  return enqueueCommand(hostId, 'INTERRUPT', '{}', sessionId);
}

/** Sidebar action: terminate a session. */
function sidebarTerminate(hostId, sessionId) {
  if (!sessionId) throw new Error('Chưa chọn session');
  return enqueueCommand(hostId, 'TERMINATE', '{}', sessionId);
}

/** Sidebar action: ping the agent (connectivity test). */
function sidebarPing(hostId) {
  return enqueueCommand(hostId, 'PING', '{}', '');
}

// ---------------------------------------------------------------------------
// M11 approval workflow (Sprint 6)
// ---------------------------------------------------------------------------

/** Pending approvals for the dashboard (PENDING only, newest first). */
function getPendingApprovals() {
  return readTable_('APPROVALS')
    .filter(function (a) { return a.status === 'PENDING'; })
    .reverse();
}

/** Sidebar action: approve a pending approval (command-level or provider-level). */
function sidebarApprove(hostId, approvalId, sessionId, providerApprovalId) {
  if (!approvalId) throw new Error('Thiếu approval_id');
  var payload = JSON.stringify({
    approval_id: approvalId,
    session_id: sessionId || '',
    provider_approval_id: providerApprovalId || '',
    decided_by: Session.getActiveUser().getEmail() || 'sidebar'
  });
  return enqueueCommand(hostId, 'APPROVE', payload, sessionId || '');
}

/** Sidebar action: deny a pending approval. */
function sidebarDeny(hostId, approvalId, sessionId, providerApprovalId) {
  if (!approvalId) throw new Error('Thiếu approval_id');
  var payload = JSON.stringify({
    approval_id: approvalId,
    session_id: sessionId || '',
    provider_approval_id: providerApprovalId || '',
    decided_by: Session.getActiveUser().getEmail() || 'sidebar'
  });
  return enqueueCommand(hostId, 'DENY', payload, sessionId || '');
}