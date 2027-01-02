# Installation & Operations Guide — AI Server (agent)

> Trước khi bắt đầu: deploy Apps Script Web App theo
> [appsscript-deploy.md](appsscript-deploy.md) — lấy `RAI_WEBAPP_URL` +
> `RAI_AGENT_TOKEN`. Không cần Google Cloud project hay service account.

## 1. Cài đặt một lần

```powershell
cd d:\_Project\GitClone\remote-ai-cli
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
```

Script làm gì (idempotent, chạy lại được khi upgrade):

1. Kiểm tra Python ≥ 3.11
2. Tạo `.venv` + `pip install -e .`
3. Tạo `.env` từ `.env.example` (nếu chưa có) — **bắt buộc điền**
   `RAI_WEBAPP_URL` + `RAI_AGENT_TOKEN`
4. Tạo thư mục `data/`, `logs/`, `backups/`
5. Health check import
6. Đăng ký Task Scheduler `RAI-Agent` (khởi động khi user đăng nhập,
   watchdog tự restart sau 5s khi crash)

## 2. Cấu hình

`.env` (secret, KHÔNG commit):

```
RAI_WEBAPP_URL=https://script.google.com/macros/s/.../exec
RAI_AGENT_TOKEN=<AGENT_TOKEN trong Script properties>
```

`config.yaml` (không chứa secret):

- `host.id` — id duy nhất của AI Server
- `agent.projects` — whitelist dự án (nguồn duy nhất; sheet không thêm được)
- `agent.claude` / `agent.codex` — exe, permission_mode, approval_policy. CLI nào chưa cài thì agent bỏ qua và ghi cảnh báo trong log
- `polling.*` — chu kỳ poll thích ứng (busy 4s / idle 25s / deep-idle 60s)

## 3. Vận hành

| Việc | Lệnh |
|---|---|
| Start | `Start-ScheduledTask -TaskName RAI-Agent` |
| Stop | `scripts\stop-agent.ps1` |
| Health check | `scripts\health-check.ps1` (exit 0 = khỏe) |
| Upgrade | `scripts\upgrade.ps1` (tự backup DB, giữ 7 bản) |
| Log | `logs\agent.log` (rotating 5MB × 5) |

## 4. Security checklist

- [ ] `.env` không nằm trong git (`.gitignore` đã loại trừ)
- [ ] Token chỉ có trong Script Properties + `.env` AI Server
- [ ] Trang tính không share cho người khác
- [ ] `agent.projects` chỉ chứa dự án thật sự muốn cho AI chạy
- [ ] `project_root_dirs` (tùy chọn) giới hạn thêm phạm vi thư mục
