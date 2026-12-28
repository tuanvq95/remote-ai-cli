# Troubleshooting Guide (M14)

Dò theo triệu chứng → nguyên nhân → cách sửa. Bắt đầu từ
`scripts\health-check.ps1` và `logs\agent.log`.

## Agent không chạy

| Triệu chứng | Nguyên nhân | Sửa |
|---|---|---|
| Task không chạy | Chưa install / task bị xóa | `scripts\install.ps1` |
| Task Running nhưng không có process | `.env` thiếu/sai | Điền `.env`, xem [installation.md](installation.md) §2 |
| Agent crash vòng lặp | Dependency vỡ sau upgrade | `scripts\upgrade.ps1`; nếu vẫn lỗi: `pip install -e .` thủ công trong `.venv` |
| `data/stop.flag` tồn tại | stop-agent chạy rồi không start lại | Xóa flag + `Start-ScheduledTask -TaskName RAI-Agent` |

## Sheets không kết nối

| Triệu chứng | Nguyên nhân | Sửa |
|---|---|---|
| Health check fail, log 403 | Spreadsheet chưa share cho service account | Share Editor cho email `...iam.gserviceaccount.com` (manual-setup §4) |
| Health check fail, log 401/invalid_grant | Service account key sai/hết | Tải key mới, cập nhật `credentials/` |
| `RAI_SPREADSHEET_ID is not set` | Thiếu `.env` | Copy `.env.example` → `.env` |
| Log đầy "retrying" 429 | Quota Sheets chạm trần | Tăng `command_interval_seconds`, giảm `max_rows_per_flush` |
| Sidebar dot luôn OFFLINE dù agent chạy | `host.id` khác nhau 2 đầu | `config.yaml host.id` phải đúng với PROJECTS/COMMANDS sheet |

## Session không tạo được

| Triệu chứng | Nguyên nhân | Sửa |
|---|---|---|
| FAILED "not whitelisted" | Project `allowed≠TRUE` | Đặt `allowed=TRUE` trong PROJECTS sheet |
| FAILED "outside allowed roots" | cwd ngoài `project_root_dirs` | Sửa `config.yaml` hoặc chọn project khác |
| FAILED "claude CLI not found" | Chưa cài Claude Code | `npm install -g @anthropic-ai/claude-code` |
| FAILED "codex CLI not found" | Chưa cài Codex | `npm install -g @openai/codex` |
| Session ERROR ngay khi tạo | CLI chưa login | `claude login` / `codex login` trên máy A |

## Prompt không chạy

| Triệu chứng | Nguyên nhân | Sửa |
|---|---|---|
| Send xong không có output | Agent OFFLINE | Xem mục "Agent không chạy" |
| Command FAILED "Unknown session" | Session đã CLOSED/bị xóa | Tạo session mới |
| Prompt treo ở RUNNING mãi | Turn chết nhưng process sống | Interrupt → tạo lại session; check log provider |
| Output vào nhầm session | Không xảy ra (E2E-10 test) — nếu thấy, báo bug kèm command_id | — |

## Approval (M11)

| Triệu chứng | Nguyên nhân | Sửa |
|---|---|---|
| Approval tự TIMEOUT | Không ai duyệt trong `approval_timeout_seconds` | Duyệt nhanh hơn, hoặc tăng timeout trong config |
| Approve nhưng action không chạy | Approval đã TIMEOUT trước đó | Tạo lại lệnh |
| Codex hỏi approval mãi | Sidebar không gửi được APPROVE (Apps Script cũ) | Deploy lại `appsscript/Code.gs` + `Sidebar.html` |

## Output / Sidebar

| Triệu chứng | Nguyên nhân | Sửa |
|---|---|---|
| Output chậm 5–10s | Batch flush 10s + poll 2.5s — by design | Giảm `output_flush_interval_seconds` nếu muốn nhanh hơn (chạm quota) |
| Mất output cũ | Retention purge (`output_retention_days`) | Tăng số ngày trong config |
| Sidebar lỗi "Thiếu approval_id" | Approvals sheet bị sửa tay sai format | Không sửa cột A/H tay; dùng nút Approve/Deny |
| Auto-scroll nhảy lung tung | Bug cũ — đã fix: chỉ scroll khi đang ở đáy | Bỏ tick auto-scroll nếu vẫn khó chịu |

## Log cần đọc ở đâu

```
logs/agent.log            # log chính: ERROR cần đọc đầu tiên
logs/agent-stdout.log     # stdout khi chạy qua watchdog
data/agent.sqlite         # truth: SELECT * FROM commands ORDER BY rowid DESC LIMIT 20;
```

Truy vấn nhanh (cần `sqlite3` CLI hoặc Python):

```powershell
.venv\Scripts\python.exe -c "import sqlite3; c=sqlite3.connect('data/agent.sqlite'); [print(r) for r in c.execute('SELECT command_id,action,status,error FROM commands ORDER BY rowid DESC LIMIT 10')]"
```

## Khi vẫn không xử được

1. Chạy `scripts\health-check.ps1` — chụp kết quả
2. Lấy 50 dòng ERROR cuối: `Select-String " ERROR " logs\agent.log | Select -Last 50`
3. Test thủ công từng tầng: `rai-agent` foreground → check HOSTS sheet →
   `enqueueCommand('host-a1','PING','{}','')` từ Apps Script editor