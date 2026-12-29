# REMOTE AI CONTROLLER
## Development Roadmap & Task Backlog

**Version:** 2.0  
**Platform:** Windows + Python + Google Sheets + Google Apps Script  
**AI Providers:** Claude Code + OpenAI Codex  
**Architecture:** Local Python Agent + Apps Script Web App + Google Sheets Sidebar

---

# 1. Project Overview

## 1.1. Mục tiêu

Xây dựng hệ thống cho phép điều khiển Claude Code và Codex đang chạy trên máy A thông qua Google Sheets Sidebar trên máy B.

Người dùng có thể:

- Tạo và quản lý AI sessions.
- Chọn project trên máy A.
- Gửi prompt cho Claude Code hoặc Codex.
- Theo dõi output trực tiếp.
- Gửi input bổ sung vào terminal.
- Interrupt hoặc terminate session.
- Quản lý nhiều session.
- Theo dõi trạng thái thực thi.
- Phê duyệt hoặc từ chối các hành động cần xác nhận.

## 1.2. Phạm vi kiến trúc

Không sử dụng Google Cloud Services riêng biệt.

Các thành phần bị loại bỏ:

- Google Cloud Project riêng.
- Google Cloud Service Account.
- Google Sheets API.
- Cloud Run.
- Cloud SQL.
- Firestore.
- Secret Manager.

Thay thế bằng Google Apps Script Web App và Spreadsheet Service.

Lưu ý: Apps Script vẫn chạy trên hạ tầng Google, nhưng dự án không cần tự triển khai hoặc quản lý Google Cloud Service.

---

# 2. System Architecture

## 2.1. Tổng quan

```text
                  MACHINE B
             Google Sheets Sidebar
                      |
                      |
                google.script.run
                      |
                      v
             Google Apps Script
                (Sidebar API)
                      |
                      v
                Google Sheets
                      ^
                      |
                SpreadsheetApp
                      |
                      |
              Apps Script Web App
                      ^
                      |
                  HTTPS
                      |
                      v
                  MACHINE A
               Python Agent
                      |
          +-----------+-----------+
          |           |           |
        SQLite    Terminal     Security
                   Manager
          |           |
          |      +----+----+
          |      |         |
          |    Claude     Codex
          |      Code      App Server
          |
       Local State
```

## 2.2. Machine A – Windows Python Agent

Chịu trách nhiệm:

- Poll command từ Apps Script Web App.
- Xác thực command.
- Quản lý session.
- Quản lý terminal process.
- Khởi chạy Claude Code và Codex.
- Thu thập output.
- Lưu trạng thái vào SQLite.
- Đồng bộ output lên Google Sheets thông qua Apps Script.
- Phục hồi session khi Agent khởi động lại.

## 2.3. Machine B – Google Sheets Sidebar

Chịu trách nhiệm:

- Hiển thị giao diện điều khiển.
- Chọn project.
- Tạo session.
- Gửi prompt.
- Gửi input.
- Interrupt / terminate session.
- Hiển thị output và trạng thái.
- Quản lý approval.

Sidebar giao tiếp với Apps Script thông qua `google.script.run`.

Không gọi trực tiếp Python Agent.

## 2.4. Google Apps Script

Có hai vai trò:

**A. Sidebar API**

Nhận request từ Sidebar và xử lý:

- Tạo command.
- Đọc sessions.
- Đọc output.
- Đọc danh sách project.
- Quản lý approvals.

**B. Web App API**

Nhận request HTTPS từ Python Agent và xử lý:

- Poll command.
- Claim command.
- Cập nhật command status.
- Đồng bộ output.
- Cập nhật session status.
- Heartbeat.
- Đồng bộ trạng thái host.

Python Agent không truy cập Google Sheets trực tiếp.

---

# 3. Data Architecture

## 3.1. Data storage

Sử dụng hai nơi lưu dữ liệu với mục đích khác nhau.

| Storage | Vai trò |
|---|---|
| SQLite trên máy A | Nguồn dữ liệu runtime chính |
| Google Sheets | Giao diện điều khiển và dữ liệu đồng bộ |

SQLite là nguồn dữ liệu authoritative cho trạng thái thực thi.

Google Sheets không được xem là database transaction hoặc distributed lock system.

## 3.2. SQLite tables

| Table | Mục đích |
|---|---|
| hosts | Thông tin máy A |
| projects | Danh sách project |
| sessions | Thông tin AI sessions |
| commands | Command queue và lịch sử |
| output_events | Output events |
| approvals | Approval requests |
| agent_config | Cấu hình Agent |
| process_registry | Thông tin process đang chạy |

## 3.3. Google Sheets structure

Tạo 7 sheets:

| Sheet | Nội dung |
|---|---|
| HOSTS | Host status, heartbeat |
| PROJECTS | Danh sách project |
| SESSIONS | Danh sách session |
| COMMANDS | Command queue |
| OUTPUT | AI output |
| APPROVALS | Approval requests |
| CONFIG | Cấu hình chung |

## 3.4. Command schema

```json
{
  "command_id": "uuid",
  "host_id": "windows-machine-01",
  "session_id": "session-uuid",
  "command_type": "SEND_PROMPT",
  "payload": {
    "prompt": "Analyze this project"
  },
  "status": "PENDING",
  "created_at": "ISO-8601",
  "expires_at": null,
  "attempt_count": 0,
  "idempotency_key": "uuid"
}
```

Command statuses:

```text
PENDING
   |
CLAIMED
   |
RUNNING
   |
   +---- COMPLETED
   |
   +---- FAILED
   |
   +---- EXPIRED
```

Không tự động retry command nếu không xác định được command đã được thực thi hay chưa.

## 3.5. Session statuses

```text
CREATING
IDLE
RUNNING
WAITING_INPUT
WAITING_APPROVAL
INTERRUPTING
STOPPED
ERROR
```

## 3.6. Output event schema

```json
{
  "protocol_version": 1,
  "event_id": "uuid",
  "host_id": "windows-machine-01",
  "session_id": "session-uuid",
  "sequence": 100,
  "event_type": "OUTPUT",
  "timestamp": "ISO-8601",
  "data": {
    "content": "AI response..."
  }
}
```

Sử dụng `sequence` để xác định thứ tự output và hỗ trợ đồng bộ tiếp tục khi mất kết nối.

---

# 4. Communication Design

## 4.1. Machine B → Apps Script

Sử dụng:

```javascript
google.script.run
  .withSuccessHandler(handleSuccess)
  .withFailureHandler(handleError)
  .createCommand(payload);
```

Không dùng `fetch()` trực tiếp từ Sidebar để truy cập Python Agent.

## 4.2. Machine A → Apps Script Web App

Python Agent gọi HTTPS endpoint của Apps Script Web App.

Ví dụ request:

```http
POST /macros/s/DEPLOYMENT_ID/exec
Content-Type: application/json
```

Payload:

```json
{
  "action": "poll_commands",
  "host_id": "windows-machine-01",
  "token": "AGENT_SHARED_SECRET",
  "last_sequence": 100
}
```

Response:

```json
{
  "success": true,
  "commands": []
}
```

Các action chính:

| Action | Chức năng |
|---|---|
| heartbeat | Cập nhật trạng thái host |
| poll_commands | Lấy command mới |
| claim_command | Claim command |
| update_command | Cập nhật trạng thái command |
| sync_output | Đồng bộ output |
| sync_session | Đồng bộ session |
| sync_projects | Đồng bộ project |
| get_config | Lấy cấu hình Agent |

## 4.3. Authentication

Không sử dụng Service Account.

Sử dụng shared secret giữa Python Agent và Apps Script.

Yêu cầu:

- Secret được tạo ngẫu nhiên.
- Lưu trong cấu hình bảo mật trên máy A.
- Không lưu secret trong Git.
- Không hiển thị secret trong Sidebar.
- Apps Script lưu secret trong Script Properties.
- Kiểm tra token cho tất cả request từ Agent.
- Không ghi token vào logs.
- Có cơ chế thay đổi secret.

Do Apps Script Web App không cung cấp đầy đủ khả năng kiểm tra HTTP headers theo cách server thông thường, có thể truyền token trong JSON body và kiểm tra trong `doPost(e)`.

Không đưa secret vào URL query string.

**Lưu ý bảo mật:** Shared secret không thay thế HTTPS, giới hạn quyền truy cập Web App và các cơ chế bảo vệ command. Cần kiểm tra chính sách deployment của tài khoản Google Workspace đang sử dụng.

## 4.4. Polling strategy

| Component | Interval |
|---|---:|
| Python command polling | 2–3 giây |
| Python heartbeat | 15 giây |
| Output sync | 1.5–3 giây |
| Sidebar output refresh | 2–3 giây |

Yêu cầu:

- Không tạo request polling chồng nhau.
- Batch output trước khi gửi.
- Có retry với exponential backoff.
- Có giới hạn kích thước payload.
- Có sequence number.
- Có checkpoint để resume output.

Không nên gọi Apps Script cho từng dòng terminal output.

---

# 5. Development Milestones

## M01 – Project Foundation

**Mục tiêu:** Khởi tạo cấu trúc dự án và môi trường phát triển.

Tasks:

- [ ] M01-T01: Tạo Git repository.
- [ ] M01-T02: Tạo Python project.
- [ ] M01-T03: Thiết lập Python virtual environment.
- [ ] M01-T04: Tạo cấu trúc source code.
- [ ] M01-T05: Thiết lập dependency management.
- [ ] M01-T06: Thiết lập logging.
- [ ] M01-T07: Thiết lập configuration management.
- [ ] M01-T08: Thiết lập Ruff và type checking.
- [ ] M01-T09: Thiết lập pytest.
- [ ] M01-T10: Tạo README và development guide.
