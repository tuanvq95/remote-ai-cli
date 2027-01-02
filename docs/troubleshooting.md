# Troubleshooting Guide

Dò theo triệu chứng → nguyên nhân → cách sửa. Bắt đầu từ
`scripts\health-check.ps1` và `logs\agent.log`.

## Agent không chạy

| Triệu chứng | Nguyên nhân | Sửa |
|---|---|---|
| Task không chạy | Chưa install / task bị xóa | Bấm đúp `setup.cmd` |
| Task Running nhưng không có process | `.env` thiếu/sai | Chạy lại `setup.cmd` để nhập lại link và mã |
| Lệnh đứng mãi ở `chờ`, task ở `Ready` | Agent không chạy. Bản cài cũ để agent trong một cửa sổ PowerShell, đóng cửa sổ là agent tắt | Chạy lại `setup.cmd`, agent sẽ chạy không có cửa sổ |
| Cửa sổ quản lý báo `Đã tắt` nhưng agent vẫn nhận lệnh | Agent đang chạy bản cũ, trước khi có cửa sổ quản lý | Bấm **Bật**: agent cũ được tắt và bật lại bằng bản mới |
| Cửa sổ quản lý hiện logo Python trên taskbar hoặc thanh dock | Chưa tạo được `.venv\Scripts\ai-server-manager.exe`, nên cửa sổ chạy bằng `pythonw.exe` | Đóng cửa sổ, chạy `powershell -ExecutionPolicy Bypass -File scripts\build-manager.ps1`, rồi mở lại `manager.cmd` |
| Agent crash vòng lặp | Dependency vỡ sau upgrade | `scripts\upgrade.ps1`; nếu vẫn lỗi: `pip install -e .` thủ công trong `.venv` |
| `data/stop.flag` tồn tại | stop-agent chạy rồi không start lại | Xóa flag + `Start-ScheduledTask -TaskName RAI-Agent` |

## Web App không kết nối

| Triệu chứng | Nguyên nhân | Sửa |
|---|---|---|
| `unauthorized` trong log | Token sai / đã rotate | Copy lại `AGENT_TOKEN` từ Project Settings → Script properties, cập nhật `.env` |
| `HTTP 403` | Deployment bị xóa / đổi access | Deploy lại Web App (Execute as Me, Anyone) |
| Lệnh báo `quá hạn` | AI Server tắt hoặc mất mạng lâu hơn `agent.command_ttl_seconds` (300s) | Gõ lại lệnh, hoặc tăng giá trị này |
| Chậm / timeout | Apps Script cold start | Bình thường; agent tự retry với backoff. Nếu kéo dài: kiểm tra quota trong Apps Script exec dashboard |
| Chọn dự án/session báo `vi phạm quy tắc xác thực dữ liệu` | Apps Script đang chạy bản cũ, dropdown chặn giá trị ngoài danh sách | Cập nhật `Views.js`, chạy `setupRai`, rồi **Deploy → Manage deployments → Edit → New version → Deploy** |
| Lệnh gõ không được nhận | Ô nhập không phải F2 / sheet khác tên | Kiểm tra sheet `Điều khiển`, ô F2; chạy `setupRai` trong editor nếu thiếu |

## Session có vấn đề

| Triệu chứng | Nguyên nhân | Sửa |
|---|---|---|
| Session `ERROR` sau restart | Process AI chết khi agent restart | `/resume` (giữ context qua provider_session_id) hoặc `/end` + `/new` |
| Prompt treo ở `RUNNING` | Turn AI đang chạy thật | `/stop` để ngắt; nếu vẫn treo: `/end` rồi `/new` |
| `Unknown project` | Dự án không có trong `config.yaml` | Thêm vào `agent.projects`, restart agent |
| `AI Server chưa cài hoặc chưa bật codex` (hoặc `claude`) | Không tìm thấy CLI khi agent khởi động, hoặc `enabled: false` | Cài CLI hoặc điền `agent.<tên>.exe`, kiểm tra `enabled` trong `config.yaml`, rồi restart agent |
| Không tạo được session mới | Đủ `max_sessions` | `/end` session cũ hoặc tăng `agent.max_sessions` |

## Lệnh / approval

| Triệu chứng | Nguyên nhân | Sửa |
|---|---|---|
| `/ok <mã>` hoặc `/no <mã>` báo yêu cầu hết hiệu lực | Mã thuộc yêu cầu đã hết hạn, đã xử lý hoặc thuộc session khác | Kiểm tra session đang mở và mã ở dòng 3. Gửi lại prompt nếu cần tạo yêu cầu mới |
| `Không xác nhận được CLI đã nhận quyết định duyệt` | Không rõ quyết định đã tới lượt chạy trên CLI hay chưa | Kiểm tra trạng thái lượt chạy và kết quả của thao tác trước khi thử lại |
| Lệnh xác nhận báo lỗi ngay sau nâng cấp | Apps Script và agent đang chạy khác phiên bản | Áp dụng [quy trình nâng cấp cùng phiên bản](appsscript-deploy.md#nâng-cấp-bản-đã-deploy) |
| Approval giữa turn không hiện | `approval_policy: never` | Set `on-request` trong `config.yaml` (codex) |
| Lệnh `/...` báo lỗi | Lệnh không tồn tại | `/help` để xem danh sách |

## Dữ liệu

| Triệu chứng | Nguyên nhân | Sửa |
|---|---|---|
| Sheet phình to | Output chưa purge | Mặc định tự purge sau `output_retention_days` (7); kiểm tra log "Purged" |
| Mất lịch sử sau upgrade | DB cũ không backup | `scripts\upgrade.ps1` tự backup trước khi nâng; khôi phục từ `backups/` |
| Sheet hiển thị chậm | View render mỗi lần sync | Bình thường với <1000 dòng; purge định kỳ giữ view nhẹ |
