/**
 * ClientApi.js — the actions of machine B's All-in-One tab (CLIENT_TOKEN).
 *
 * view: the lists (projects, sessions, samples, unfinished commands, requests
 * waiting for approval) in full, and the conversation of one session from the
 * number `since` on.
 */

/** What every view answer carries. `props` is getProperties(). */
function viewStatus_(props) {
  return {
    rev: toRev_(props[REV_PROPERTY]),
    last_contact: props.cfg_last_heartbeat || '',
    server_time: new Date().toISOString(),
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
      return { event_id: o.row_id, command_id: o.command_id, content: o.content };
    }),
  });
}
