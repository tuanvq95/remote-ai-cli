# Sprint Plan – Remote AI Controller

**Ngày bắt đầu:** 2026-12-28
**Nguồn plan:** `.claude/.task/main.md` (v1.0)

## Sprint Overview

| Sprint | Milestones | Goal | Trạng thái |
| --- | --- | --- | --- |
| S1 | M01 + M02 | Project foundation + Google Sheets A↔B communication | ⏳ In progress |
| S2 | M03 + M04 | SQLite persistence + Agent core (poll/claim/dispatch) | 🔜 |
| S3 | M05 + Spike PTY/SDK | Terminal Manager + spike Claude Code headless | 🔜 |
| S4 | M06 + M08 | Claude adapter + Session Manager (multi-session) | ✅ Code done (chưa commit) |
| S5 | M09 + M10 | Sheets Sidebar UI + Output synchronization | ✅ Code done (chưa commit) |
| S6 | M07 + M11 + M12 | Codex adapter + Approval workflow + Recovery | ✅ Code done (chưa commit) |
| S7 | M13 + M14 | Windows deployment + Testing & docs → MVP | 🔜 |

## Adjustments vs. original plan (main.md)

1. **Security schema sớm:** project whitelist, idempotency key, command expiry nằm trong command schema từ S1/S2 (không đợi M11). M11 giữ approval workflow + audit.
2. **Spike trước, code sau:** spike rate-limit Sheets (cuối S1) và spike Claude Code headless (S3) phải cho bằng chứng trước khi chốt design.
3. **Codex đẩy xuống S6:** Claude adapter đủ chứng minh kiến trúc; Codex chỉ là thêm provider.

## Sprint 1 – M01 + M02 chi tiết

### M01 – Project Foundation

- [x] T1.1 Repository `remote-ai-cli` đã tồn tại (git init)
- [x] T1.2 Python project structure (`src/remote_ai_cli/`)
- [x] T1.3 Apps Script project structure (`appsscript/Code.gs` + `appsscript.json`)
- [x] T1.4 Virtual environment + dependency management (`pyproject.toml`, pip editable install)
- [x] T1.5 `.env.example`
- [x] T1.6 `config.yaml` + loader (pydantic validation, secret từ env)
- [x] T1.7 Logging (stdout + rotating file 5MB × 5)
- [x] T1.8 Formatting & linting (ruff check + format, mypy config sẵn)
- [x] T1.9 README.md
- [x] T1.10 `.gitignore` (credentials/, .env, logs/, data/ loại trừ)

### M02 – Google Sheets Integration

- [ ] T2.1 (MANUAL — chờ bạn làm, hướng dẫn đã sẵn) Google Cloud Project + enable Sheets API + Service Account — hướng dẫn `docs/manual-setup.md`
- [x] T2.2 Spreadsheet schema: HOSTS, PROJECTS, SESSIONS, COMMANDS, OUTPUT, APPROVALS, CONFIG — `sheets_schema.py` (code) + `docs/sheets-schema.md` (docs)
- [x] T2.3 `SheetsClient` (auth, read_range, append_rows, batch_update)
- [x] T2.4 Retry + exponential backoff (tenacity, chỉ retry 429/5xx/network, reraise)
- [x] T2.5 Command reader — poll PENDING → claim batchUpdate → verify re-read (chống race) → finish; TTL expiry; 5 tests
- [x] T2.6 Output writer — buffer in-RAM, flush 1 batch/10s, giữ buffer khi lỗi để retry; 5 tests
- [x] T2.7 Connection health check (read CONFIG, không raise)
- [x] T2.8 Apps Script: `bootstrapSheets()` + menu + `enqueueCommand()` test helper
- [ ] T2.9 **Spike rate-limit:** đo chu kỳ poll + batch write thực tế → chốt tham số vào `config.yaml` ⚠️ cần spreadsheet thật
- [ ] T2.10 Verification end-to-end: máy A đọc command do tay tạo, ghi output ⚠️ cần spreadsheet thật

**Kiểm chứng đã chạy:** `pytest` 13/13 pass · `ruff check`/`format` sạch · `rai-agent` khởi động, báo lỗi config dễ hiểu khi thiếu .env, import OK.

### Bonus (pull-forward từ S3): Spike Claude Code headless ✅

Làm sớm vì kết quả ảnh hưởng trực tiếp đến verify được Sprint 1 (test PING thật qua Claude):

- `claude -p --output-format stream-json` → structured JSON, có `session_id` + `result` + `is_error` — **không cần đọc ANSI**
- `--resume <session_id>` → giữ context, session_id ổn định (đã verify bằng câu hỏi truy hồi)
- CLI có sẵn `--bg / attach / logs / stop` cho background sessions
- **Spike 2 ✅:** interrupt qua `control_request` stdin hoạt động — turn bị abort (`terminal_reason=aborted_streaming`), process sống tiếp prompt được. Protocol stdin: `{"type":"user","message":{...}}`. Bài học Windows: binary pipe, gọi thẳng `claude.exe`, đọc `read1()`.
- **Kết luận M06:** adapter dùng headless mode, PTY chỉ fallback. Rủi ro còn lại: permission-mode khi chạy xa (spike con trong M06).
- Báo cáo: `spikes/s3-claude-headless/SPIKE_REPORT.md` (commits f2bdb88, 122e206)

## Sprint 2 – M03 + M04 (code side hoàn thành — commit 1759197)

### M03 – Local Database

- [x] T3.1–3.8 Database + migrations + 7 bảng (hosts, projects, sessions, commands, events, approvals, sync_checkpoints) — `db.py`, WAL mode
- [x] T3.9–3.11 Repositories: Command / Event / Session — `repositories.py`
- [x] T3.12 Transaction handling (context manager, rollback)
- [x] T3.13 Database backup (online `sqlite3backup`, test restore)
- [x] Tests: idempotent insert (E2E-14), single-winner claim, TTL expiry, gapless sequence, unsynced recovery, reopen persistence, whitelist check, backup/restore, rollback

### M04 – Agent Core

- [x] T4.1–4.4 AgentCore loop: bootstrap, lifecycle, poll, dispatch — `agent_core.py`
- [x] T4.5 Command validator: **project whitelist gate trước execute (E2E-15, security sớm)**
- [x] T4.6 Host registration + heartbeat (SQLite truth, Sheets mirror best-effort)
- [x] T4.7 Output sync loop: events persist SQLite trước → flush Sheets batch → mark synced
- [x] T4.8 Graceful shutdown (SIGINT/SIGTERM, final flush)
- [x] T4.9 Reconnect handling (API error không chết loop — test ExplodingReader)
- [x] T4.10 Command idempotency (local DB UNIQUE command_id + conditional claim UPDATE)
- [x] T4.11 Boot recovery: CLAIMED cũ → FAILED("agent restarted") — prompt chưa xác định kết quả không tự chạy lại (M12)
- [ ] T4.12 Worker health monitoring — gộp vào S6 (M12)
- Tests: 7 test mới incl. idempotency double-poll, whitelist block/allow, crash recovery

**Kiểm chứng:** pytest **30/30** · mypy strict **clean** · ruff **clean** · format clean.

### Còn blocked (cần spreadsheet thật từ bạn)

- T2.9 spike rate-limit, T2.10 verify end-to-end, và smoke test agent thật (health check + heartbeat lên Sheet).

## Sprint 4 – M06 + M08 (code side hoàn thành — CHƯA commit theo yêu cầu)

### M06 – Claude Code Integration

- [x] T6.1 Provider interface chung — `providers/base.py` (`SessionProvider` Protocol, `ProviderSession`, `ProviderEvent`, `ProviderStatus` — status là enum từ JSON event, không parse ANSI)
- [x] T6.2 Claude adapter headless — `providers/claude_provider.py`:
  - 1 process `claude --input-format stream-json --output-format stream-json --verbose` / session
  - Binary pipe + `read1()` (bài học spike 2), stderr tách riêng làm log
  - Auto-detect `claude.exe` (đường npm trực tiếp, không qua shim)
  - Prompts serialize: prompt giữa turn → queue, tự gửi khi nhận `result` (E2E-07)
  - Interrupt = control message stdin, không kill process
  - `--permission-mode` / `--allowedTools` cấu hình được (rủi ro spike #2)
- [x] T6.3 Status detection từ structured events: init→IDLE, assistant→RUNNING, result(ok)→IDLE, result(error)→ERROR
- [x] T6.4 Provider session id persistence: `provider_session_id` capture từ event đầu tiên, ghi SQLite (dùng cho `--resume` recovery ở M12)
- [x] T6.5 Permission handling: `config.yaml > agent.claude.permission_mode/allowed_tools` — chạy xa nên set `plan`/`dontAsk` để không treo

### M08 – Session Management

- [x] T8.1 Session Manager — `session_manager.py`: create / send_prompt / interrupt / terminate / close, registry trong SQLite
- [x] T8.2 Provider session mapping (claude → adapter, extensible cho codex S6)
- [x] T8.3 Working dir validation: bắt buộc absolute + whitelist root qua `agent.project_root_dirs` (E2E-15, chống payload cwd escape)
- [x] T8.4 Max session limit — `agent.max_sessions` (mặc định 10)
- [x] T8.5 Session isolation: terminate 1 session không ảnh hưởng session khác (test)
- [x] T8.6 AgentCore dispatch action: CREATE_SESSION / SEND_PROMPT / INTERRUPT / TERMINATE / CLOSE_SESSION / PING — thay stub echo của S2
- [x] T8.7 Boot reconciliation: sau restart, session cũ → ERROR (provider process đã mất), không tự chạy lại prompt
- [x] T8.8 Whitelist gate cho CREATE_SESSION: check `project_id` trong payload trước khi tạo (trước đây chỉ check session có sẵn)

### Tests (23 test mới, tổng 60/60 pass)

- `test_session_manager.py` (17): whitelist/unknown project/provider, cwd validation, limit, prompt routing đúng session (E2E-10), terminate isolation + idempotent, provider_session_id persistence, status transitions, reconcile boot
- `test_agent_dispatch.py` (6): dispatch 6 action qua AgentCore, unknown action → FAILED, prompt vào session unknown → FAILED
- `test_claude_provider.py` (7): parse stream-json events (init/assistant/result ok/error), prompt serialization queue, interrupt message shape — không cần CLI thật

**Kiểm chứng:** pytest **60/60** · mypy strict **clean** (src+tests) · ruff check/format **clean** · `rai-agent` khởi động đúng (báo lỗi config thiếu .env như cũ).

### Còn lại của S4 (cần Claude CLI thật + spreadsheet)

- Smoke test end-to-end: tạo session thật qua CREATE_SESSION command, gửi prompt, interrupt turn đang chạy (verify adapter với CLI thật, không chỉ fake).
- Spike con permission-mode khi chạy xa (rủi ro spike #2 — cần prompt thật buộc dùng tool).

## Sprint 5 – M09 + M10 (code side hoàn thành — CHƯA commit)

### M09 – Google Sheets Sidebar

- [x] T9.1–9.3 Apps Script menu + Sidebar launcher + HTML — `appsscript/Code.gs` (`showSidebar`, menu "Remote AI") + `appsscript/Sidebar.html`
- [x] T9.4 UI glassmorphism (Liquid Glass-inspired): backdrop blur, gradient accent, dark mode qua `prefers-color-scheme`
- [x] T9.5 Host status: dot ONLINE/OFFLINE + heartbeat tự suy OFFLINE nếu quá 90s không update — `getDashboard()`
- [x] T9.6–9.8 Selectors: project (chỉ hiện project `allowed=TRUE`), provider (claude), session
- [x] T9.9–9.11 Prompt input + Send (Ctrl+Enter) — `sidebarSendPrompt()` enqueue SEND_PROMPT
- [x] T9.12–9.13 Interrupt (turn abort) + Terminate (confirm trước) buttons
- [x] T9.14 Session list với status badge (IDLE/RUNNING/ERROR/CREATING), click để chọn
- [x] T9.15 Error notifications: toast (server errors hiện qua `withFailureHandler`)
- [x] T9.16 Connection indicator + refresh; polling dashboard 5s
- [x] Server API: `getDashboard()`, `getOutput()`, `sidebarCreateSession/SendPrompt/Interrupt/Terminate/Ping` — máy B chỉ ghi COMMANDS PENDING đúng protocol

### M10 – Output Synchronization

- [x] T10.1–10.7 Event envelope + sequence + chunking + batching + SQLite buffer — đã có từ S1/S2 (agent_core `emit_event` → events table → flush batch)
- [x] T10.8–10.10 Sidebar output renderer + auto-scroll (checkbox, chỉ scroll khi đang ở đáy) — `#output` box, render theo stream (stdout/stderr/system/result khác màu)
- [x] T10.11 History pagination: `getOutput(sessionId, afterSeq, limit)` — incremental theo seq, không tải lại toàn bộ
- [x] T10.12 Duplicate event detection: `EventRepository.append` trả seq của row có sẵn khi event_id trùng (INSERT OR IGNORE)
- [x] T10.13 Output retention policy: `agent.output_retention_days` (mặc định 7) — purge synced events SQLite + blank OUTPUT sheet rows cũ (block update gộp, rate-limit 1 lần/ngày) — `agent_core.purge_old_events()`
- [x] ANSI stripping (T10 "ANSI formatting support"): strip escape trước khi ghi Sheet — `ansi.py`, gọi tại `emit_event` boundary; fast-path khi không có `\x1b`

### Tests (12 test mới, tổng 72/72 pass)

- `test_output_sync.py` (12): strip ANSI (color/cursor/OSC hyperlink/control chars), dedupe event_id, offline-then-reconnect giữ thứ tự seq (E2E-13), purge SQLite (bỏ qua unsynced), purge sheet rows, rate-limit purge

**Kiểm chứng:** pytest **72/72** · mypy strict **clean** · ruff check/format **clean** · imports OK.

### Còn lại của S5 (cần spreadsheet thật)

- Deploy Apps Script (dán Code.gs + tạo file Sidebar.html trong Apps Script editor) và test Sidebar với spreadsheet thật.
- Verify polling feel thực tế (dashboard 5s / output 2.5s) với quota Sheets API — liên quan spike T2.9 còn blocked.
- Sidebar chỉ hỗ trợ provider `claude`; thêm codex khi M07 xong (S6).

## Sprint 6 – M07 + M11 + M12 (code side hoàn thành — CHƯA commit)

### Spike trước (theo nguyên tắc plan): Codex App Server ✅

- `spikes/s6-codex-app-server/` — 3 spike + SPIKE_REPORT.md
- **Protocol chính thức có sẵn trong CLI:** `codex app-server generate-json-schema`
  → không cần reverse-engineer; adapter bám theo schema 0.180.0
- Handshake + thread/start đã verify thật (không cần auth); turn/start pipeline
  verify thật (403 chỉ vì chưa `codex login` — chờ auth để test model call)
- Bài học Windows: handshake phải đọc inline trước khi reader thread nhận pipe
  (deadlock shim), initialize phải đăng ký pending correlation

### M07 – Codex Integration

- [x] T7.1 Research Codex App Server protocol — JSON-RPC 2.0 newline-delimited stdio (spike + schema chính thức)
- [x] T7.2 Codex process launcher — `providers/codex_provider.py` `_CodexServer`: 1 process dùng chung cho mọi session (server đa thread), npm shim `codex.cmd` + shell=True
- [x] T7.3 JSON-RPC client — correlation theo request id, request/response/notification/server-request 4 loại message
- [x] T7.4 Initialization handshake — initialize + `notifications/initialized`, inline-read tránh deadlock Windows
- [x] T7.5 Thread creation — `thread/start` (cwd, approvalPolicy, sandbox, model từ config)
- [x] T7.6 Thread resume — `thread/resume` khi `provider_session_id` đã có (recovery M12)
- [x] T7.7 Turn start — `turn/start` với `input:[{type:"text",text:...}]`, fire-and-forget
- [x] T7.8 Turn interrupt — `turn/interrupt` với threadId + turnId đang chạy (track từ `turn/started`)
- [x] T7.9 Event reader — agentMessage delta/completed → text events; commandExecution → log events; error → status ERROR
- [x] T7.10 Approval handling — server→client `item/*/requestApproval` → `ProviderEvent(kind="approval_request")` → M11
- [x] T7.11 Status synchronization — `thread/status/changed` map: active→RUNNING, active+waitingOnApproval→PENDING_APPROVAL, idle→IDLE, systemError→ERROR; `turn/completed` xác định kết quả
- [x] T7.12 Provider session persistence — threadId ghi SQLite ngay khi start (không đợi event đầu tiên)

### M11 – Security and Approval

- [x] T11.1 Project whitelist — đã có từ S2/S4 (giữ nguyên)
- [x] T11.2 Command validation — đã có từ S2/S4
- [x] T11.4 Approval workflow — `approval_manager.py` + AgentCore gate:
  - `agent.approve_actions` config: action nào phải chờ duyệt (mặc định trống)
  - Command nhạy cảm → tạo approval row (SQLite + mirror APPROVALS sheet) → chờ APPROVE/DENY
  - DENIED/TIMEOUT → command FAILED với lý do rõ (E2E-16)
- [x] T11.5 Sensitive action detection — qua `approve_actions` config (danh sách action cần duyệt)
- [x] T11.6 Provider permission configuration — codex `approval_policy` (never/on-request) + claude `permission_mode` (có sẵn)
- [x] T11.8 Audit logging — mọi quyết định ghi events stream (`[approval] ... -> APPROVED/DENIED (by X)`) + cột decided_by/decided_at
- [x] T11.10 Command expiration — đã có từ S1/S2 (TTL)
- [x] T11.11 Approval timeout — `agent.approval_timeout_seconds` (mặc định 600s); boot expire approval mồ côi; timeout → TIMEOUT status
- [x] Actions APPROVE/DENY mới trong COMMANDS (machine B gửi, payload `{approval_id, session_id?, provider_approval_id?, decided_by}`)
- [x] Provider-level approvals (codex mid-turn): status PENDING_APPROVAL mới; resolve qua `resolve_approval()` → decision accept/decline
- [x] Sidebar: panel Approvals (Approve/Deny buttons), provider Codex trong selector, badge PENDING_APPROVAL — `Code.gs` (`getPendingApprovals`, `sidebarApprove/Deny`) + `Sidebar.html`
- [ ] T11.3/T11.7/T11.9 — user authorization / credential protection / session access control: đã có từ trước (service account key không vào git, sheet chỉ chứa protocol data); review lại ở S7

### M12 – Recovery and Reliability

- [x] T12.1–12.2 Google API reconnect + network recovery — đã có từ S1/S2 (retry tenacity + buffer giữ khi lỗi)
- [x] T12.3 Process crash recovery — codex app-server chết → `check_worker_health()` phát hiện trong heartbeat, emit event cảnh báo; claude child death → reader thread tự report ERROR
- [x] T12.4 Stale command detection — CLAIMED cũ → FAILED khi boot (có từ S2); approval PENDING khi boot → TIMEOUT
- [x] T12.5 Heartbeat timeout — sidebar tự suy OFFLINE sau 90s (có từ S5)
- [x] T12.6 SQLite checkpoint recovery — events SQLite-first, flush lại khi online (có từ S2)
- [x] T12.7 Pending output recovery — đã có (unsynced events kept + retry)
- [x] T12.8 Duplicate command prevention — UNIQUE command_id + conditional claim (có từ S2)
- [x] T12.9 Session state reconciliation — boot: session → ERROR (có từ S4); **mới: codex thread resume qua `provider_session_id`** — restart agent có thể resume thread cũ thay vì mất context
- [x] T12.10 Graceful shutdown — mở rộng: stop codex app-server process cùng manager.close_all()
- [x] T12.11 Log rotation — có từ S1
- Worker health monitoring (T4.12 dời từ S2) → gộp vào T12.3 ✅

### Tests (26 test mới, tổng 98/98 pass)

- `test_codex_provider.py` (13): thread status mapping (idle/active/waitingOnApproval/systemError), agentMessage delta, turn completed ok/failed/interrupted, notification lọc theo threadId, item completed (agentMessage + commandExecution), approval server-request → callback + PENDING_APPROVAL, unknown server request → empty result, response correlation, error response, turn tracking
- `test_approval.py` (13): ApprovalManager CRUD + decide idempotent + aliases (denied/reject) + timeout expiry; AgentCore gating: DENIED → FAILED không chạy action (E2E-16), APPROVED → chạy + prompt tới provider, non-sensitive không cần approval, APPROVE/DENY commands, approve unknown/missing id → FAILED, sheet-side decision reconcile, boot expire

**Kiểm chứng:** pytest **98/98** · mypy strict **clean** (src) · ruff check/format **clean** · smoke test adapter thật: handshake + thread/start OK, turn pipeline OK (403 chỉ vì chưa login codex).

### Còn lại của S6 (cần bạn làm)

- `codex login` (ChatGPT auth hoặc API key) → verify turn thật + interrupt giữa turn (E2E-05, E2E-09).
- Test approval mid-turn thật: set `agent.codex.approval_policy: on-request` + prompt buộc dùng command.
- Deploy Apps Script mới (Code.gs + Sidebar.html) lên spreadsheet thật.

### Definition of Done (S1)

- Python app khởi động, load config, logging hoạt động.
- Script đọc được command từ Sheet và ghi status OUTPUT.
- Retry/backoff hoạt động (test với API key sai → không crash).
- Không có credential nào trong git.