# Installation & Operations Guide — AI Server (agent)

> Trước khi bắt đầu: deploy Apps Script Web App theo
> [appsscript-deploy.md](appsscript-deploy.md) — lấy `RAI_WEBAPP_URL` +
> `RAI_AGENT_TOKEN`. Không cần Google Cloud project hay service account.

## 1. Cài đặt một lần

**Bấm đúp `setup.cmd`** ở thư mục gốc của repo. Không cần quyền quản trị.

Chuẩn bị sẵn: link Web App (`/exec`) và `AGENT_TOKEN`. Claude Code hoặc Codex đã
cài và đã đăng nhập bằng tài khoản Windows này.

| Bước | Script làm | Bạn làm |
|---|---|---|
| 1. Python | Tìm Python ≥ 3.11, tạo `.venv` | Đồng ý cài bằng winget nếu chưa có |
| 2. Thư viện | `pip install -e .`, tạo `data/`, `logs/`, `backups/` | — |
| 3. Kết nối và dự án | Thử kết nối thật rồi mới lưu `.env`; ghi dự án vào `config.yaml` | Dán link và mã, chọn thư mục dự án |
| 4. Tự chạy | Đăng ký Task Scheduler `RAI-Agent`, chạy khi đăng nhập Windows | — |
| 5. Khởi động | Bật agent, chờ tới khi kết nối được (tối đa 2 phút) | — |

Chạy lại lúc nào cũng được: phần đang chạy tốt được giữ nguyên, agent được khởi
động lại. Dùng cách này để thêm dự án hoặc đổi kết nối.

Chạy từ PowerShell thay cho bấm đúp:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
```

## 2. Cấu hình

`setup.cmd` đã điền `.env` và `agent.projects`. Chỉ sửa tay khi cần đổi mục khác,
rồi khởi động lại agent.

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

Bấm đúp `manager.cmd` để mở cửa sổ quản lý. Đóng cửa sổ này không làm tắt agent.

| Thẻ / nút | Làm được gì |
|---|---|
| Bật · Tắt · Khởi động lại | Điều khiển agent. Hỏi lại nếu có session đang chạy dở |
| Dự án | Thêm hoặc bỏ thư mục trong `config.yaml`. Agent tự khởi động lại để áp dụng |
| Session | Tạo, mở tiếp, dừng lượt, đóng. Liệt kê cả session Claude có sẵn trên máy của các dự án đã khai báo (trạng thái "Có sẵn"); bấm **Mở tiếp** thì session đó mới hiện trên Sheet và app, nội dung cũ không được gửi lên |
| Mức sử dụng | Hạn mức Claude 5 giờ và tuần: đã dùng bao nhiêu phần trăm, reset lúc nào (đọc lại mỗi 5 phút khi đang mở thẻ này). Agent cũng đọc mỗi 5 phút để app All-in-One hiện được; việc đọc không gửi prompt nên không tốn hạn mức. Số token Claude theo ngày, dự án hoặc session. Chưa có Codex |

Đừng dùng cùng một session ở hai nơi (agent và VS Code hoặc terminal) cùng lúc.

Các lệnh tương đương:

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
