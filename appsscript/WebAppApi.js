/**
 * WebAppApi.js — doPost(e): the HTTP API of the AI server (the agent) and the client
 * (the All-in-One client, ClientApi.js).
 *
 * Request:  POST {"token": "...", "action": "sync"|"claim"|"setup"|"submit"|"view", ...}
 * Response: {"success": true, ...} | {"success": false, "error": "..."}
 *
 * Security (main.md §4.3): token from Script Properties; constant-time compare;
 * token never logged, never in the URL query string.
 */

// Each action takes one token only, so the client's token cannot act as the agent.
const ACTION_TOKENS = {
  sync: 'AGENT_TOKEN',
  claim: 'AGENT_TOKEN',
  setup: 'AGENT_TOKEN',
  submit: 'CLIENT_TOKEN',
  view: 'CLIENT_TOKEN',
};

function doPost(e) {
  let body;
  try {
    body = JSON.parse(e.postData.contents);
  } catch (err) {
    return json_({ success: false, error: 'invalid JSON body' });
  }

  const action = String(body.action || '');
  const known = Object.prototype.hasOwnProperty.call(ACTION_TOKENS, action);
  const authorized = known
    ? checkToken_(body.token, ACTION_TOKENS[action])
    : checkToken_(body.token, 'AGENT_TOKEN') || checkToken_(body.token, 'CLIENT_TOKEN');
  if (!authorized) {
    return json_({ success: false, error: 'unauthorized' });
  }
  if (!known) {
    return json_({ success: false, error: 'unknown action: ' + action });
  }

  try {
    const properties = PropertiesService.getScriptProperties();
    if (action === 'view') {
      const unchanged = viewUnchanged_(body, properties.getProperties());
      if (unchanged) return json_(Object.assign({ success: true }, unchanged));
    }
    const spreadsheetId = properties.getProperty(SPREADSHEET_ID_PROPERTY);
    if (!spreadsheetId) {
      return json_({ success: false, error: 'spreadsheet not configured: run setupRai in the editor' });
    }
    // A Web App runs without the editor's active spreadsheet.
    const spreadsheet = SpreadsheetApp.openById(spreadsheetId);
    const result = withStore(spreadsheet, function (store) {
      if (action === 'setup') {
        applyLayout_(spreadsheet);
        renderAll_(spreadsheet, store);
        return {};
      }
      if (action === 'claim') {
        const claimed = handleClaim_(store, body);
        if (claimed.command) renderAll_(spreadsheet, store);
        return claimed;
      }
      if (action === 'view' || action === 'submit') {
        const templates = readTemplates_(spreadsheet.getSheetByName(UI_SHEET));
        if (action === 'view') {
          return handleView_(store, body, properties.getProperties(), templates);
        }
        const submitted = handleSubmit_(store, body, templates);
        if (store.dirty) renderAll_(spreadsheet, store);
        return submitted;
      }
      const synced = handleSync_(store, body);
      // Idle polls change nothing: only the host clock is redrawn.
      if (store.dirty) {
        renderAll_(spreadsheet, store);
      } else if (body.heartbeat) {
        const ui = spreadsheet.getSheetByName(UI_SHEET);
        if (ui) renderHeader_(ui, store, getOpenSession_());
      }
      return synced;
    });
    return json_(Object.assign({ success: true }, result));
  } catch (err) {
    console.error(err);
    return json_({ success: false, error: 'server error' });
  }
}

/**
 * sync: heartbeat, output, command/session/approval state in; pending commands
 * out. Every inbound item is idempotent, so the agent may safely resend it.
 */
function handleSync_(store, body) {
  const now = new Date().toISOString();
  const list = function (value) {
    return Array.isArray(value) ? value : [];
  };

  if (body.heartbeat) updateConfig_('last_heartbeat', now);
  // Not in the sheet and without a new `rev`: every view answer carries it.
  if (Array.isArray(body.limits)) {
    updateConfig_('limits', JSON.stringify({ read_at: now, windows: body.limits }));
  }
  if (Array.isArray(body.projects)) applyProjects_(store, body.projects);

  // --- output (only what belongs in the "Trả lời" column) ---
  const seen = {};
  store.ofKind('output').forEach(function (o) {
    seen[o.row_id] = true;
  });
  list(body.events).forEach(function (ev) {
    if (ev.stream !== 'stdout' && ev.stream !== 'reply') return;
    const rowId = 'ev_' + ev.event_id;
    if (seen[rowId]) return;
    seen[rowId] = true;
    store.add({
      row_id: rowId,
      kind: 'output',
      session_id: ev.session_id,
      command_id: ev.command_id,
      content: ev.chunk,
      ts: ev.ts || now,
    });
  });

  list(body.command_updates).forEach(function (u) {
    applyCommandUpdate_(store, u, now);
  });

  const isDeleted = function (s) {
    return s.status === 'DELETED';
  };
  list(body.sessions).forEach(function (s) {
    if (!isDeleted(s)) applySession_(store, s, now);
  });

  list(body.approvals).forEach(function (a) {
    if (!a.approval_id) return;
    const row =
      store.find('approval', 'approval_id', a.approval_id) ||
      store.add({ kind: 'approval', approval_id: a.approval_id, ts: now });
    const fields = { status: a.status, updated_at: now };
    if (a.session_id) fields.session_id = a.session_id;
    if (a.detail) fields.detail = a.detail;
    if (a.decided_by) fields.decided_by = a.decided_by;
    store.set(row, fields);
  });

  // Last, so that nothing above adds a row of a deleted session again.
  list(body.sessions).filter(isDeleted).forEach(function (s) {
    deleteSession_(store, s.session_id);
  });

  // --- retention ---
  if (body.purge_before) {
    store.removeWhere(function (r) {
      const finished = r.kind === 'command' && (r.status === 'DONE' || r.status === 'FAILED');
      const disposable = finished || r.kind === 'output' || r.kind === 'approval';
      return disposable && r.ts !== '' && r.ts < body.purge_before;
    });
  }

  const commands = store
    .ofKind('command')
    .filter(function (r) {
      return r.status === 'PENDING';
    })
    .slice(0, 20)
    .map(toCommand_);
  const pendingApprovalIds = store.ofKind('approval')
    .filter(function (approval) { return approval.status === 'PENDING'; })
    .map(function (approval) { return approval.approval_id; });
  return { commands: commands, server_time: now, pending_approval_ids: pendingApprovalIds };
}

/** Replace the project list (ids and names only) with the AI server's. */
function applyProjects_(store, projects) {
  const incoming = projects
    .filter(function (p) {
      return p.project_id;
    })
    .map(function (p) {
      return [String(p.project_id), String(p.name || p.project_id)];
    });
  const current = store.ofKind('project').map(function (p) {
    return [p.project_id, p.title];
  });
  if (JSON.stringify(incoming) === JSON.stringify(current)) return;
  store.removeWhere(function (r) {
    return r.kind === 'project';
  });
  incoming.forEach(function (p) {
    store.add({ row_id: 'prj_' + p[0], kind: 'project', project_id: p[0], title: p[1] });
  });
}

function toCommand_(row) {
  return {
    command_id: row.row_id,
    row_id: row.row_id,
    session_id: row.session_id,
    content: row.content,
    prompt: row.detail === 'prompt',
    approval_id: row.approval_id,
    created_at: row.ts,
  };
}

function applyCommandUpdate_(store, update, now) {
  const row = store.find('command', 'row_id', update.command_id);
  if (!row) return;
  const finished = row.status === 'DONE' || row.status === 'FAILED';
  // A late CLAIMED/RUNNING must not reopen a finished command.
  if (finished && update.status !== 'DONE' && update.status !== 'FAILED') return;
  // The agent reports again after a restart: nothing new, nothing to save.
  if (row.status === update.status && (!update.error || update.error === row.reply)) return;
  const fields = { status: update.status, finished_at: now };
  if (update.error) fields.reply = update.error;
  store.set(row, fields);

  // A failed /new from the sheet removes its placeholder and reopens the
  // previous session. From the client the chat stays, with the error in it.
  if (update.status !== 'FAILED' || row.content.split(/\s+/)[0] !== '/new') return;
  const placeholder = store.find('session', 'session_id', row.session_id);
  if (!placeholder || placeholder.status !== 'CREATING') return;
  if (row.detail === CLIENT_NEW) return store.set(placeholder, { status: 'ERROR' });
  store.removeWhere(function (r) {
    return r === placeholder;
  });
  if (getOpenSession_() === row.session_id) setOpenSession_(row.user);
  // Keep the error visible in the history that is now on screen.
  store.set(row, { session_id: row.user });
}

function applySession_(store, session, now) {
  if (!session.session_id) return;
  const row =
    store.find('session', 'session_id', session.session_id) ||
    store.add({ kind: 'session', session_id: session.session_id, ts: now });
  const fields = {};
  ['status', 'provider', 'project_id', 'title', 'mode', 'provider_session_id'].forEach(
    function (key) {
      if (session[key]) fields[key] = session[key];
    }
  );
  store.set(row, fields);

  if (session.status !== 'ERROR' && session.status !== 'CLOSED') return;
  // Turns cut off by a restart or a closed session never finish on their own.
  store.ofKind('command').forEach(function (c) {
    if (c.session_id === session.session_id && c.status === 'RUNNING') {
      store.set(c, { status: 'FAILED', reply: 'Lượt chạy bị ngắt' });
    }
  });
}

/** Its history goes too. The agent repeats this after a restart. */
function deleteSession_(store, sessionId) {
  if (!sessionId) return;
  store.removeWhere(function (r) {
    return r.session_id === sessionId;
  });
  if (getOpenSession_() === sessionId) setOpenSession_('');
}

/**
 * claim: atomically take one pending command. Returns it or {command: null}.
 */
function handleClaim_(store, body) {
  const row = store.find('command', 'row_id', body.command_id || '');
  if (!row || row.status !== 'PENDING') return { command: null };
  store.set(row, {
    status: 'CLAIMED',
    claimed_by: body.host_id,
    claimed_at: new Date().toISOString(),
  });
  return { command: toCommand_(row) };
}

function checkToken_(token, propertyName) {
  const expected = PropertiesService.getScriptProperties().getProperty(propertyName) || '';
  if (!expected) return false;
  return constantTimeEquals_(String(token || ''), expected);
}

function constantTimeEquals_(a, b) {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) {
    diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  }
  return diff === 0;
}

function updateConfig_(key, value) {
  // Heartbeat state lives in Script Properties (not the sheet): no extra
  // sheet writes per heartbeat, and nothing sensitive in cells.
  PropertiesService.getScriptProperties().setProperty('cfg_' + key, value);
}

function json_(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(
    ContentService.MimeType.JSON
  );
}
