# Remote AI Controller

Điều khiển AI coding agent (Claude Code, Codex CLI) chạy trên máy A từ Google Sheets Sidebar trên máy B — không cần truy cập trực tiếp máy A.

**Kiến trúc:** Python Agent (máy A) ↔ Google Sheets API v4 (command queue) ↔ Google Apps Script Sidebar (máy B). Trạng thái cục bộ: SQLite.

📋 Development plan: `.claude/.task/main.md` · Sprint tracking: `.claude/.task/sprints/SPRINT_PLAN.md`

## Trạng thái

✅ **MVP code-complete** (S1–S7): Sheets A↔B communication, SQLite persistence,
agent core, Claude + Codex adapters, multi-session, Sidebar UI, output sync,
approval workflow, recovery, Windows deployment scripts.
Còn lại: verify với spreadsheet thật + `codex login` (cần thao tác tay).

## Tính năng

- 🖥️ Điều khiển Claude Code + Codex CLI từ xa qua Google Sheets Sidebar
- 📡 Command queue: idempotent, claim trước khi chạy, TTL expiry
- 🔒 Security: project whitelist, cwd whitelist, approval workflow (APPROVE/DENY + timeout + audit)
- 💾 SQLite là truth — mất mạng không mất lịch sử; output buffer + retry
- ♻️ Recovery: boot reconciliation, provider thread resume, worker health monitoring
- 🪟 Windows deployment: Task Scheduler auto-start, watchdog, health check, upgrade + backup

## Cấu trúc

```
├── src/remote_ai_cli/       # Python agent (máy A)
│   ├── agent_core.py        # poll/claim/dispatch + output sync + approvals
│   ├── session_manager.py   # multi-session lifecycle
│   ├── approval_manager.py  # M11 approval workflow
│   ├── providers/           # claude_provider.py, codex_provider.py
│   ├── sheets_client.py     # Sheets API + retry/backoff
│   └── config.py            # config.yaml + .env (pydantic)
├── appsscript/              # Apps Script Sidebar (máy B) — copy vào editor
├── scripts/                 # install / run / stop / health / upgrade (PowerShell)
├── docs/
│   ├── manual-setup.md      # Google Cloud setup (thao tác tay, 1 lần)
│   ├── installation.md      # Cài đặt + vận hành máy A
│   ├── user-guide.md        # Sử dụng Sidebar từ máy B
│   ├── troubleshooting.md   # Symptoms → fixes
│   └── sheets-schema.md     # Protocol giữa 2 máy
├── spikes/                  # Evidence spikes (claude headless, codex app-server)
└── tests/                   # 116 tests — unit + E2E scenarios
```

## Cài đặt nhanh (máy A)

```powershell
# 1. Google Cloud + spreadsheet: làm theo docs/manual-setup.md
# 2. Cài đặt:
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
# 3. Điền .env, rồi:
Start-ScheduledTask -TaskName RAI-Agent
```

Chi tiết: [docs/installation.md](docs/installation.md).

## Phát triển

```powershell
pytest                              # 116 tests
.venv\Scripts\python.exe -m pytest --cov=remote_ai_cli   # coverage
ruff check . && ruff format .       # lint
mypy src                            # type check
```

## Tài liệu

- [Manual setup — Google Cloud + Spreadsheet](docs/manual-setup.md)
- [Installation & operations](docs/installation.md)
- [User guide — máy B](docs/user-guide.md)
- [Troubleshooting](docs/troubleshooting.md)
- [Sheets protocol schema](docs/sheets-schema.md)