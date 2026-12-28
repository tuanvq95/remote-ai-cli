# Installation & Operations Guide (M13) — máy A (agent)

> Trước khi bắt đầu: hoàn thành [manual-setup.md](manual-setup.md)
> (Google Cloud project, service account, spreadsheet, share Editor).

## 1. Cài đặt một lần

```powershell
cd d:\_Project\GitClone\remote-ai-cli
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
```

Script làm gì (idempotent, chạy lại được khi upgrade):

1. Kiểm tra Python ≥ 3.11
2. Tạo `.venv` + `pip install -e .`
3. Tạo `.env` từ `.env.example` (nếu chưa có) — **bắt buộc điền**
   `GOOGLE_APPLICATION_CREDENTIALS` + `RAI_SPREADSHEET_ID`
4. Tạo thư mục `data/`, `logs/`, `backups/`, `credentials/`
5. Health check import
6. Đăng ký Task Scheduler `RAI-Agent`: chạy khi logon, tự restart sau 1 phút
   nếu crash, không giới hạn số lần restart

## 2. Cấu hình

- ** Secrets:** chỉ trong `.env` (gitignore). Không bao giờ đưa credential
  vào `config.yaml`, Google Sheets, hay code.
- **`config.yaml`:** host id, polling interval, provider adapters, whitelist
  roots, approval settings. Comments trong file giải thích từng mục.
- **Bật/tắt provider:** `agent.claude.enabled`, `agent.codex.enabled`.
  Machine B chỉ thấy provider nào agent đã đăng ký.

### Yêu cầu CLI trên máy A

| Provider | Cài đặt | Auth |
|---|---|---|
| Claude Code | `npm install -g @anthropic-ai/claude-code` | `claude login` hoặc `ANTHROPIC_API_KEY` |
| Codex | `npm install -g @openai/codex` | `codex login` (ChatGPT) hoặc API key |

Kiểm tra: `claude --version`, `codex --version`, `codex login status`.

## 3. Khởi động / dừng / restart

```powershell
# Start (sau khi đã install)
Start-ScheduledTask -TaskName RAI-Agent

# Stop (drop stop flag + dừng task + kill process)
powershell -ExecutionPolicy Bypass -File scripts\stop-agent.ps1

# Chạy thủ công (foreground, xem log trực tiếp)
.venv\Scripts\python.exe -m remote_ai_cli
```

Watchdog: `scripts\run-agent.ps1` (được Task Scheduler gọi) tự restart agent
sau 5s nếu crash; chỉ dừng thật khi có `data/stop.flag`.

## 4. Health check

```powershell
powershell -ExecutionPolicy Bypass -File scripts\health-check.ps1
```

Kiểm tra: task state, agent process, độ tươi của `logs/agent.log` (< 120s),
SQLite tồn tại, 3 dòng ERROR gần nhất trong log. Exit code 0 = healthy.

Trên máy B: mở Sidebar → dot xanh ONLINE nghĩa là heartbeat < 90s.

## 5. Upgrade

```powershell
powershell -ExecutionPolicy Bypass -File scripts\upgrade.ps1
```

Thứ tự: backup SQLite (giữ 7 bản trong `backups/`) → `git pull` → reinstall
deps → restart task. Rollback nếu cần: dừng agent, copy
`backups\agent-<stamp>.sqlite` đè `data\agent.sqlite`, start lại.

## 6. Log & dữ liệu

| Đường dẫn | Nội dung |
|---|---|
| `logs/agent.log` | Log chính, rotate 5MB × 5 |
| `logs/agent-stdout.log` | stdout khi chạy qua watchdog |
| `data/agent.sqlite` | Truth: commands, events, sessions, approvals |
| `backups/` | Bản backup DB khi upgrade |

SQLite là source of truth; Sheets chỉ là transport + view. Mất mạng không
mất gì — events buffer trong SQLite và flush lại khi online.

## 7. Security checklist (M11)

- [ ] `.env` + `credentials/` không trong git (đã gitignore sẵn)
- [ ] `project_root_dirs` trong `config.yaml` giới hạn cwd session
- [ ] Project whitelist: chỉ project `allowed=TRUE` trong PROJECTS sheet chạy được
- [ ] `agent.approve_actions`: thêm action cần duyệt tay (ví dụ `[TERMINATE]`)
- [ ] Claude: `permission_mode: plan` khi chạy xa không ai trông
- [ ] Codex: `approval_policy: never` (unattended) hoặc `on-request` (duyệt từng bước)