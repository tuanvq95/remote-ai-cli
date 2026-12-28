# Remote AI Controller

Điều khiển AI coding agent (Claude Code, Codex CLI) chạy trên máy A từ Google Sheets Sidebar trên máy B — không cần truy cập trực tiếp máy A.

**Kiến trúc:** Python Agent (máy A) ↔ Google Sheets API v4 (command queue) ↔ Google Apps Script Sidebar (máy B). Trạng thái cục bộ: SQLite.

📋 Development plan: `.claude/.task/main.md` · Sprint tracking: `.claude/.task/sprints/SPRINT_PLAN.md`

## Trạng thái

🚧 **Sprint 1** — Project foundation (M01) + Google Sheets integration (M02).

## Cấu trúc

```
├── src/remote_ai_cli/       # Python agent
│   ├── config.py            # config.yaml + .env loader
│   ├── logging_setup.py
│   ├── sheets_schema.py     # sheet names + columns (source of truth)
│   ├── sheets_client.py     # Sheets API client, retry/backoff
│   ├── command_reader.py    # poll + claim + finish commands
│   ├── output_writer.py     # buffered batch output sync
│   └── agent_main.py        # entry point: polling loops
├── appsscript/              # Apps Script (máy B) — copy vào script editor
├── docs/
│   ├── manual-setup.md      # Google Cloud setup (thao tác tay, 1 lần)
│   └── sheets-schema.md     # protocol giữa 2 máy
└── tests/
```

## Cài đặt (máy A)

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
copy .env.example .env   # rồi điền theo docs/manual-setup.md
rai-agent
```

## Phát triển

```powershell
pytest          # tests
ruff check .    # lint
ruff format .   # format
mypy src        # type check
```

## Tài liệu

- [Manual setup — Google Cloud + Spreadsheet](docs/manual-setup.md)
- [Sheets protocol schema](docs/sheets-schema.md)