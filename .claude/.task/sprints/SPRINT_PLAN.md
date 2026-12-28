# Sprint Plan – Remote AI Controller

**Ngày bắt đầu:** 2026-12-28
**Nguồn plan:** `.claude/.task/main.md` (v1.0)

## Sprint Overview

| Sprint | Milestones | Goal | Trạng thái |
| --- | --- | --- | --- |
| S1 | M01 + M02 | Project foundation + Google Sheets A↔B communication | ⏳ In progress |
| S2 | M03 + M04 | SQLite persistence + Agent core (poll/claim/dispatch) | 🔜 |
| S3 | M05 + Spike PTY/SDK | Terminal Manager + spike Claude Code headless | 🔜 |
| S4 | M06 + M08 | Claude adapter + Session Manager (multi-session) | 🔜 |
| S5 | M09 + M10 | Sheets Sidebar UI + Output synchronization | 🔜 |
| S6 | M07 + M11 + M12 | Codex adapter + Approval workflow + Recovery | 🔜 |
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

### Definition of Done (S1)

- Python app khởi động, load config, logging hoạt động.
- Script đọc được command từ Sheet và ghi status OUTPUT.
- Retry/backoff hoạt động (test với API key sai → không crash).
- Không có credential nào trong git.