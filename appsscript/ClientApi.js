/**
 * ClientApi.js — the actions of the All-in-One client (CLIENT_TOKEN).
 *
 * view: the lists (projects, sessions, samples, unfinished commands, requests
 * waiting for approval) in full, and the conversation of one session from the
 * number `since` on.
 * submit: one line typed by the user, for an existing session or a new one. The
 * client chooses `command_id`, so sending again after a lost answer is safe.
 */

const COMMAND_ID_PATTERN = /^[A-Za-z0-9_-]{8,64}$/;
const MAX_TITLE_CHARS = 60;

/** What every view answer carries. `props` is getProperties(). */
function viewStatus_(props) {
  return {
    rev: toRev_(props[REV_PROPERTY]),
    last_contact: props.cfg_last_heartbeat || '',
    server_time: new Date().toISOString(),
    limits: JSON.parse(props.cfg_limits || 'null'),
  };
}

/** The answer when nothing was saved since the client last read, else null.
 *  Needs Script Properties only, so a waiting client never opens the sheet. */
function viewUnchanged_(body, props) {
  const status = viewStatus_(props);
  if (Number(body.since) !== status.rev) return null;
  return Object.assign({ unchanged: true }, status);
}

/** Call with the store lock held, so rows and `rev` belong together. */
function handleView_(store, body, props, templates) {
  const status = viewStatus_(props);
  const sessionId = String(body.session_id || '');
  const since = Number(body.since) || 0;
  // A number from the future comes from another sheet: start over.
  const everything = since <= 0 || since > status.rev;
  const isNews = function (row) {
    return row.session_id === sessionId && (everything || Number(row.rev) > since);
  };
  const commands = store.ofKind('command');
  const lastUsed = {};
  commands.forEach(function (c) {
    if (c.ts > (lastUsed[c.session_id] || '')) lastUsed[c.session_id] = c.ts;
  });

  // Rows are in the order of their arrival: `after` is the last command typed before an output.
  const after = {};
  let lastCommand = '';
  store.rows.forEach(function (row) {
    if (row.session_id !== sessionId) return;
    if (row.kind === 'command') lastCommand = row.row_id;
    if (row.kind === 'output') after[row.row_id] = lastCommand;
  });

  return Object.assign(status, {
    projects: store.ofKind('project').map(function (p) {
      return { project_id: p.project_id, name: p.title };
    }),
    sessions: store.ofKind('session').map(function (s) {
      return {
        session_id: s.session_id,
        title: s.title,
        provider: s.provider,
        project_id: s.project_id,
        status: s.status,
        mode: s.mode,
        last_used: lastUsed[s.session_id] || s.ts,
      };
    }),
    samples: Object.keys(templates).map(function (name) {
      return { name: name, description: templates[name].description };
    }),
    active: commands
      .filter(function (c) {
        return c.status !== 'DONE' && c.status !== 'FAILED';
      })
      .map(function (c) {
        return { command_id: c.row_id, session_id: c.session_id, status: c.status };
      }),
    approvals: store
      .ofKind('approval')
      .filter(function (a) {
        return a.status === 'PENDING';
      })
      .map(function (a) {
        return { approval_id: a.approval_id, session_id: a.session_id, detail: a.detail };
      }),
    commands: sessionId === '' ? [] : commands.filter(isNews).map(function (c) {
      return { command_id: c.row_id, text: c.title, status: c.status, reply: c.reply, ts: c.ts };
    }),
    outputs: sessionId === '' ? [] : store.ofKind('output').filter(isNews).map(function (o) {
      return {
        event_id: o.row_id,
        command_id: o.command_id,
        content: o.content,
        after: after[o.row_id],
      };
    }),
  });
}

/**
 * A refusal ({success: false}) writes nothing. Any other answer has a command
 * row, whose status may be FAILED already.
 */
function handleSubmit_(store, body, templates) {
  const refuse = function (error) {
    return { success: false, error: error };
  };
  const id = String(body.command_id || '');
  if (!COMMAND_ID_PATTERN.test(id)) return refuse('command_id không hợp lệ');

  const existing = store.find('command', 'row_id', id);
  if (existing) return submitResult_(existing, true);

  const text = String(body.text || '');
  if (!text.trim()) return refuse('Tin trống');
  if (text.length > MAX_TEXT_CHARS) return refuse(TOO_LONG);

  let sessionId = String(body.session_id || '');
  if (body.new_session) {
    const projectId = String(body.new_session.project_id || '');
    const provider = String(body.new_session.provider || '');
    // The agent reads "/new <project> <provider> <title>" split at spaces.
    if (!/^\S+$/.test(projectId) || (provider !== 'claude' && provider !== 'codex')) {
      return refuse('Dự án hoặc loại AI không hợp lệ');
    }
    const title = shortTitle_(body.new_session.title) || shortTitle_(text);
    const line = ['/new', projectId, provider, title].join(' ');
    const ctx = { commandId: id + '-new', openSession: '', fromClient: true };
    sessionId = submitCommand_(store, line, templates, ctx).session_id;
  } else if (!sessionId || !store.find('session', 'session_id', sessionId)) {
    return refuse('Không tìm thấy cuộc chat');
  }

  const row = submitCommand_(store, text, templates, {
    commandId: id,
    openSession: sessionId,
    approvalId: String(body.approval_id || ''),
    fromClient: true,
  });
  return submitResult_(row, false);
}

function submitResult_(row, duplicate) {
  return {
    command_id: row.row_id,
    session_id: row.session_id,
    status: row.status,
    error: row.status === 'FAILED' ? row.reply : '',
    duplicate: duplicate,
  };
}

/** One line, cut between characters (never through an emoji). */
function shortTitle_(text) {
  const line = String(text || '').trim().replace(/\s+/g, ' ');
  return Array.from(line).slice(0, MAX_TITLE_CHARS).join('').trim();
}
