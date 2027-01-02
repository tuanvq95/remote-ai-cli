# Remote AI Controller

Điều khiển AI coding agent (Claude Code, Codex CLI) chạy trên một máy Windows (AI Server)
từ một Google Sheet — giao diện là trang tính bình thường, gõ lệnh vào ô.
Tab Claude trong All-in-One Messenger là Client thứ hai, không bắt buộc.

**Kiến trúc (v3.0):** Python Agent (AI Server) ↔ Apps Script Web App (HTTPS) ↔
Google Sheet (Client). Không dùng Google Cloud project, service account hay
Sheets API. Trạng thái cục bộ: SQLite.

📋 Development plan: `.claude/.task/main.md` · Sprint tracking: `.claude/.task/sprints/SPRINT_PLAN.md`

## Trạng thái

✅ **Code-complete S1–S5** (chưa chạy thật — cần deploy + smoke test):
- S1: sửa 10 lỗi lõi (whitelist, approval không chặn loop, path traversal, output dupes, resume, SQLite lock)
- S2: Apps Script Web App (`doPost` sync/claim, token, `onEdit`, sheet 3 vùng)
- S3: Agent nối Web App — prompt + lệnh `/new` `/stop` `/end` `/resume` `/open` `/ok` `/no`, polling thích ứng
- S4: approval giữa turn cho Codex (`/ok` `/no`), multi-session isolation
- S5: recovery tests, health check, docs

## Tính năng

- 📱 Điều khiển Claude Code + Codex từ Google Sheet: gõ lệnh vào ô, không sidebar
- 📡 Command queue qua Web App: idempotent, không chạy lệnh quá hạn (`command_ttl_seconds`)
- 🔒 Security: project whitelist ở AI Server (nguồn duy nhất), directory-aware path check, approval workflow với timeout + audit, escape công thức
- 💾 SQLite là truth — mất mạng không mất lịch sử; output buffer + retry + backoff
- ♻️ Recovery: boot reconciliation, resume session qua provider_session_id, worker health
- 🪟 Windows deployment: Task Scheduler auto-start, watchdog, health check, upgrade + backup

## Cấu trúc

```
├── src/remote_ai_cli/       # Python agent (AI Server)
│   ├── agent_core.py        # poll/claim/dispatch + approvals + adaptive polling
│   ├── session_manager.py   # multi-session lifecycle + resume
│   ├── apps_script_client.py# Web App HTTP client (retry, backoff, single-flight)
│   ├── transport_apps_script.py # v3.0 transport
│   ├── providers/           # claude (headless stream-json), codex (app-server JSON-RPC)
│   ├── projects.py          # whitelist từ config (authoritative)
│   └── db.py                # SQLite (WAL, lock, migration)
├── appsscript/              # Apps Script (Client): WebAppApi, DataStore, Views, OnEdit, Setup
│   └── tests/               # node --test cho logic thuần
├── setup.cmd                # cài AI Server bằng một lần bấm đúp
├── manager.cmd              # cửa sổ quản lý: bật/tắt, dự án, session, mức sử dụng
├── scripts/                 # install / run / stop / health-check / upgrade
├── docs/                    # appsscript-deploy, installation, user-guide, troubleshooting
└── tests/                   # pytest (chạy bằng .venv)
```

## Bắt đầu nhanh

1. Deploy Apps Script: [docs/appsscript-deploy.md](docs/appsscript-deploy.md)
2. Cài agent trên AI Server: bấm đúp `setup.cmd`. Chi tiết: [docs/installation.md](docs/installation.md)
3. Cách dùng: [docs/user-guide.md](docs/user-guide.md)

## Phát triển

```powershell
.venv\Scripts\python.exe -m pytest tests
.venv\Scripts\python.exe -m mypy src          # strict
.venv\Scripts\python.exe -m ruff check src tests
node --test appsscript/tests/logic.test.mjs appsscript/tests/webapp.test.mjs
```
