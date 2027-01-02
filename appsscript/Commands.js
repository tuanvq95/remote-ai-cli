/**
 * Commands.js — turn one typed line into a command row (main.md §3).
 *
 * Handled here immediately (§3.4): /open, /help, invalid commands, sample
 * command expansion. Everything else is queued for the agent on machine A.
 */

const HELP_TEXT = [
  '/help — giải thích các lệnh',
  '/projects — liệt kê dự án được phép',
  '/new <dự án> <claude|codex> [tên] — tạo session và mở luôn (tên không có khoảng trắng)',
  '/open <số> — chuyển sang session khác (số ở cột # bên trái)',
  '/status — tình trạng session đang mở',
  '/stop — ngắt lượt đang chạy, giữ session',
  '/end — đóng session',
  '/resume — mở lại session đã đóng hoặc lỗi',
  '/clear — xóa ngữ cảnh, bắt đầu hội thoại mới trong session này',
  '/compact — nén ngữ cảnh',
  '/context — xem mức dùng ngữ cảnh',
  '/model [tên] — xem hoặc đổi model',
  '/mode <chế độ> — Claude: plan, dontAsk, default, acceptEdits; Codex: read-only, workspace-write',
  '/ok <mã duyệt> — đồng ý yêu cầu có mã ở ô F3',
  '/no <mã duyệt> [lý do] — từ chối yêu cầu có mã ở ô F3',
  'Dòng không bắt đầu bằng / là prompt gửi cho AI. Lệnh mẫu ở vùng phải dùng {noidung}.',
].join('\n');

const NEEDS_SESSION = new Set([
  '/status', '/stop', '/end', '/resume', '/mode', '/ok', '/no',
  '/clear', '/compact', '/context', '/model',
]);

function submitCommand_(store, text, templates, hasEditValue) {
  const parsed = parseCommand(text);
  if (!parsed) return;
  const open = getOpenSession_();
  const session = open ? store.find('session', 'session_id', open) : null;
  const id = simpleId('cmd');
  const record = {
    row_id: id,
    command_id: id,
    kind: 'command',
    session_id: session ? open : '',
    title: parsed.raw, // what the user typed (shown in the history)
    content: parsed.raw, // what the agent executes
    status: 'PENDING',
    ts: new Date().toISOString(),
  };
  const reject = function (message) {
    record.status = 'FAILED';
    record.reply = message;
    store.add(record);
  };
  const noSession = 'Chưa mở session — dùng /new <dự án> <claude|codex> hoặc /open <số>';

  if (parsed.kind === 'prompt') {
    if (!session) return reject(noSession);
    record.detail = 'prompt';
  } else if (parsed.kind === 'unknown') {
    const template = templates[parsed.name];
    if (!template) return reject('Lệnh không hợp lệ: ' + parsed.name + '. Gõ /help để xem lệnh.');
    if (!session) return reject(noSession);
    const pattern = session.provider === 'codex' ? template.codex : template.claude;
    if (!pattern) return reject('Lệnh mẫu chưa có nội dung cho ' + session.provider);
    record.content = pattern.split('{noidung}').join(parsed.args.trim());
    record.detail = 'prompt';
  } else if (parsed.name === '/help') {
    record.status = 'DONE';
    record.reply = HELP_TEXT;
  } else if (parsed.name === '/open') {
    const target = store.ofKind('session')[Number(parsed.args.trim()) - 1];
    if (!target) return reject('/open cần số thứ tự hợp lệ ở cột #');
    setOpenSession_(target.session_id);
    store.dirty = true;
    return;
  } else if (parsed.name === '/new') {
    const args = parsed.args.trim().split(/\s+/);
    if (args.length < 2 || args.length > 3 || (args[1] !== 'claude' && args[1] !== 'codex')) {
      return reject('Cú pháp: /new <dự án> <claude|codex> [tên không có khoảng trắng]');
    }
    // Create a placeholder and open it now, so a prompt typed right after /new
    // goes to the new session, not the previous one.
    const sessionId = simpleId('s');
    store.add({
      kind: 'session',
      session_id: sessionId,
      project_id: args[0],
      provider: args[1],
      title: args[2] || '',
      status: 'CREATING',
      ts: record.ts,
    });
    record.session_id = sessionId;
    record.user = open; // restored if the agent cannot create the session
    setOpenSession_(sessionId);
  } else if (NEEDS_SESSION.has(parsed.name) && !session) {
    return reject(noSession);
  } else if (parsed.name === '/ok' || parsed.name === '/no') {
    const args = parsed.args.match(/^(\S+)(?:\s+([\s\S]+))?$/);
    if (!hasEditValue || !args || (parsed.name === '/ok' && args[2])) {
      return reject('Nhập /ok <mã duyệt> hoặc /no <mã duyệt> [lý do] theo ghi chú ở ô F3');
    }
    const [, approvalId, reason] = args;
    const approval = store.find('approval', 'approval_id', approvalId);
    if (!approval || approval.status !== 'PENDING' || approval.session_id !== open) {
      return reject('Yêu cầu đã hết hiệu lực hoặc thuộc session khác — xem lại ô F3');
    }
    const decision = parsed.name === '/ok' ? 'approve' : 'deny';
    // The old agent treats this wire command as unknown instead of choosing a request.
    record.content = '/approval-confirm ' + decision + ' ' + approvalId + (reason ? ' ' + reason : '');
    record.approval_id = approvalId;
  }
  store.add(record);
}
