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

Deliverable:

- Python project chạy được.
- Có cấu hình môi trường.
- Có logging.
- Có test framework.

Acceptance criteria:

- Có thể chạy Python Agent từ terminal.
- Có thể load configuration.
- Có thể ghi log.
- Test cơ bản chạy thành công.

## M02 – Google Apps Script Foundation

**Mục tiêu:** Xây dựng Apps Script project và Web App API.

Tasks:

- [ ] M02-T01: Tạo Google Spreadsheet.
- [ ] M02-T02: Tạo 7 sheets theo data structure.
- [ ] M02-T03: Khởi tạo Apps Script project.
- [ ] M02-T04: Thiết lập Apps Script project structure.
- [ ] M02-T05: Tạo Sidebar HTML.
- [ ] M02-T06: Tạo Sidebar API bằng `google.script.run`.
- [ ] M02-T07: Tạo Web App `doPost(e)`.
- [ ] M02-T08: Xây dựng request router theo action.
- [ ] M02-T09: Tạo response format thống nhất.
- [ ] M02-T10: Thiết lập Script Properties.
- [ ] M02-T11: Tạo shared-secret validation.
- [ ] M02-T12: Deploy Web App.
- [ ] M02-T13: Kiểm tra HTTPS communication từ Python.

Deliverable:

- Google Sheets có đầy đủ cấu trúc.
- Apps Script Web App hoạt động.
- Python có thể gửi request và nhận response.

Acceptance criteria:

- Sidebar gọi được Apps Script function.
- Web App nhận được POST request.
- Request không có token hợp lệ bị từ chối.
- Không cần Service Account.
- Không sử dụng Google Sheets API.

## M03 – Local Database

**Mục tiêu:** Xây dựng SQLite storage.

Tasks:

- [ ] M03-T01: Thiết lập SQLite.
- [ ] M03-T02: Thiết kế database schema.
- [ ] M03-T03: Tạo migration system.
- [ ] M03-T04: Tạo Host Repository.
- [ ] M03-T05: Tạo Project Repository.
- [ ] M03-T06: Tạo Session Repository.
- [ ] M03-T07: Tạo Command Repository.
- [ ] M03-T08: Tạo Output Repository.
- [ ] M03-T09: Tạo Approval Repository.
- [ ] M03-T10: Tạo transaction handling.
- [ ] M03-T11: Tạo database backup mechanism.

Deliverable:

- SQLite database hoạt động.
- Repository layer hoàn chỉnh.
- Có migration và backup.

Acceptance criteria:

- CRUD hoạt động.
- Không mất dữ liệu khi restart.
- Command và output được lưu local.
- Transaction đảm bảo consistency.

## M04 – Agent Core

**Mục tiêu:** Xây dựng Python Agent core.

Tasks:

- [ ] M04-T01: Xây dựng Agent entry point.
- [ ] M04-T02: Xây dựng application lifecycle.
- [ ] M04-T03: Xây dựng background worker.
- [ ] M04-T04: Xây dựng command polling loop.
- [ ] M04-T05: Xây dựng command dispatcher.
- [ ] M04-T06: Xây dựng heartbeat worker.
- [ ] M04-T07: Xây dựng Apps Script HTTP client.
- [ ] M04-T08: Xây dựng request timeout.
- [ ] M04-T09: Xây dựng retry mechanism.
- [ ] M04-T10: Xây dựng graceful shutdown.

Deliverable:

- Agent chạy nền trên Windows.
- Kết nối được Apps Script Web App.
- Có thể nhận và dispatch command.

Acceptance criteria:

- Agent tự polling command.
- Không xử lý trùng command đã hoàn thành.
- Có heartbeat.
- Có retry khi mất kết nối.
- Có thể shutdown an toàn.

## M05 – Terminal Manager

**Mục tiêu:** Quản lý terminal và process trên Windows.

Tasks:

- [ ] M05-T01: Nghiên cứu Windows ConPTY.
- [ ] M05-T02: Xây dựng Terminal Manager.
- [ ] M05-T03: Tạo terminal process.
- [ ] M05-T04: Quản lý process ID.
- [ ] M05-T05: Gửi input vào terminal.
- [ ] M05-T06: Thu thập terminal output.
- [ ] M05-T07: Xử lý ANSI escape sequences.
- [ ] M05-T08: Xây dựng interrupt.
- [ ] M05-T09: Xây dựng terminate.
- [ ] M05-T10: Xử lý process crash.
- [ ] M05-T11: Xây dựng process registry.

Deliverable:

- Terminal Manager có thể tạo và quản lý terminal process.

Acceptance criteria:

- Khởi chạy terminal.
- Gửi input.
- Nhận output.
- Interrupt và terminate.
- Không để process mồ côi khi Agent shutdown.

## M06 – Claude Code Integration

**Mục tiêu:** Tích hợp Claude Code.

Tasks:

- [ ] M06-T01: Kiểm tra Claude Code installation.
- [ ] M06-T02: Kiểm tra authentication.
- [ ] M06-T03: Nghiên cứu CLI interaction.
- [ ] M06-T04: Xây dựng Claude Provider.
- [ ] M06-T05: Tạo Claude session.
- [ ] M06-T06: Gửi prompt.
- [ ] M06-T07: Thu thập output.
- [ ] M06-T08: Xử lý interactive input.
- [ ] M06-T09: Xử lý permission prompt.
- [ ] M06-T10: Interrupt session.
- [ ] M06-T11: Terminate session.
- [ ] M06-T12: Kiểm tra resume session.

Deliverable:

- Claude Code có thể được điều khiển từ Python Agent.

Acceptance criteria:

- Tạo session.
- Gửi prompt.
- Nhận output.
- Xử lý input.
- Interrupt và terminate.

## M07 – Codex Integration

**Mục tiêu:** Tích hợp OpenAI Codex.

Tasks:

- [ ] M07-T01: Kiểm tra Codex installation.
- [ ] M07-T02: Kiểm tra authentication.
- [ ] M07-T03: Nghiên cứu Codex App Server protocol.
- [ ] M07-T04: Xây dựng JSON-RPC client.
- [ ] M07-T05: Quản lý stdio communication.
- [ ] M07-T06: Tạo Codex session/thread.
- [ ] M07-T07: Gửi prompt.
- [ ] M07-T08: Thu thập event.
- [ ] M07-T09: Xử lý approval.
- [ ] M07-T10: Interrupt turn.
- [ ] M07-T11: Resume conversation.
- [ ] M07-T12: Xử lý lỗi protocol.

Deliverable:

- Codex App Server integration.

Acceptance criteria:

- Tạo thread.
- Gửi prompt.
- Nhận event.
- Xử lý approval.
- Interrupt và tiếp tục conversation.

Lưu ý: Kiểm tra protocol theo phiên bản Codex đang cài đặt. Không hardcode schema dựa trên tài liệu cũ.

## M08 – Session Management

**Mục tiêu:** Quản lý nhiều AI sessions.

Tasks:

- [ ] M08-T01: Xây dựng Session Manager.
- [ ] M08-T02: Tạo session.
- [ ] M08-T03: Quản lý session state.
- [ ] M08-T04: Quản lý session lifecycle.
- [ ] M08-T05: Mapping session với provider.
- [ ] M08-T06: Mapping session với project.
- [ ] M08-T07: Resume session.
- [ ] M08-T08: Xử lý session crash.
- [ ] M08-T09: Đồng bộ session state.
- [ ] M08-T10: Kiểm tra session isolation.

Deliverable:

- Session Manager hoàn chỉnh.

Acceptance criteria:

- Quản lý được nhiều session.
- Không nhầm lẫn output giữa các session.
- Session state được lưu vào SQLite.
- Có thể khôi phục trạng thái sau restart.

## M09 – Google Sheets Sidebar

**Mục tiêu:** Xây dựng giao diện điều khiển.

Tasks:

- [ ] M09-T01: Thiết kế Sidebar UI.
- [ ] M09-T02: Xây dựng Dashboard.
- [ ] M09-T03: Hiển thị Host Status.
- [ ] M09-T04: Hiển thị Project List.
- [ ] M09-T05: Hiển thị Session List.
- [ ] M09-T06: Tạo Session UI.
- [ ] M09-T07: Gửi Prompt UI.
- [ ] M09-T08: Gửi Input UI.
- [ ] M09-T09: Interrupt UI.
- [ ] M09-T10: Terminate UI.
- [ ] M09-T11: Hiển thị Output.
- [ ] M09-T12: Hiển thị Approval UI.
- [ ] M09-T13: Xử lý loading và error state.
- [ ] M09-T14: Chống request polling chồng nhau.

Deliverable:

- Sidebar điều khiển được toàn bộ chức năng chính.

Acceptance criteria:

- Có thể tạo session.
- Có thể gửi prompt.
- Hiển thị output.
- Có thể interrupt và terminate.
- Hiển thị trạng thái Agent.

## M10 – Output Synchronization

**Mục tiêu:** Đồng bộ output giữa máy A và Google Sheets.

Tasks:

- [ ] M10-T01: Xây dựng Output Collector.
- [ ] M10-T02: Xây dựng Output Buffer.
- [ ] M10-T03: Batch output events.
- [ ] M10-T04: Xây dựng Apps Script sync endpoint.
- [ ] M10-T05: Xây dựng sequence tracking.
- [ ] M10-T06: Xây dựng checkpoint.
- [ ] M10-T07: Chống duplicate events.
- [ ] M10-T08: Resume sync khi mất kết nối.
- [ ] M10-T09: Giới hạn payload size.
- [ ] M10-T10: Xử lý output lớn.
- [ ] M10-T11: Tối ưu số lần đọc/ghi Sheets.

Deliverable:

- Output đồng bộ ổn định.

Acceptance criteria:

- Output đúng thứ tự.
- Không mất output khi reconnect.
- Không ghi trùng event.
- Không gửi request cho từng dòng output.

## M11 – Security and Approval

**Mục tiêu:** Bảo vệ hệ thống và kiểm soát hành động AI.

Tasks:

- [ ] M11-T01: Tạo shared-secret authentication.
- [ ] M11-T02: Xây dựng secret rotation.
- [ ] M11-T03: Validate request payload.
- [ ] M11-T04: Validate host ID.
- [ ] M11-T05: Project whitelist.
- [ ] M11-T06: Command allowlist.
- [ ] M11-T07: Approval workflow.
- [ ] M11-T08: Reject unauthorized command.
- [ ] M11-T09: Chống replay command.
- [ ] M11-T10: Audit log.
- [ ] M11-T11: Không log secret hoặc dữ liệu nhạy cảm.
- [ ] M11-T12: Giới hạn kích thước request.
- [ ] M11-T13: Kiểm soát quyền thực thi process.

Deliverable:

- Security layer và approval workflow.

Acceptance criteria:

- Request không hợp lệ bị từ chối.
- Chỉ project được whitelist mới được phép chạy.
- Command nguy hiểm cần approval.
- Không lưu secret trong source code.

## M12 – Recovery and Reliability

**Mục tiêu:** Đảm bảo hệ thống hoạt động ổn định.

Tasks:

- [ ] M12-T01: Xây dựng reconnect mechanism.
- [ ] M12-T02: Xây dựng exponential backoff.
- [ ] M12-T03: Xây dựng command expiration.
- [ ] M12-T04: Xây dựng idempotency.
- [ ] M12-T05: Xử lý uncertain command state.
- [ ] M12-T06: Khôi phục session metadata.
- [ ] M12-T07: Phát hiện orphan process.
- [ ] M12-T08: Phục hồi output checkpoint.
- [ ] M12-T09: Xử lý Apps Script quota errors.
- [ ] M12-T10: Xử lý Web App timeout.
- [ ] M12-T11: Giới hạn retry.
- [ ] M12-T12: Kiểm tra data consistency.

Deliverable:

- Agent có khả năng tự phục hồi.

Acceptance criteria:

- Agent tự reconnect.
- Không mất command đã lưu local.
- Không thực thi trùng command.
- Có thể tiếp tục đồng bộ sau khi mất mạng.

## M13 – Windows Deployment

**Mục tiêu:** Triển khai Agent trên máy A.

Tasks:

- [ ] M13-T01: Xây dựng startup script.
- [ ] M13-T02: Thiết lập cấu hình production.
- [ ] M13-T03: Thiết lập Windows Task Scheduler.
- [ ] M13-T04: Chạy Agent dưới logged-in user.
- [ ] M13-T05: Thiết lập working directory.
- [ ] M13-T06: Kiểm tra Claude Code environment.
- [ ] M13-T07: Kiểm tra Codex environment.
- [ ] M13-T08: Thiết lập log rotation.
- [ ] M13-T09: Thiết lập backup SQLite.
- [ ] M13-T10: Kiểm tra restart sau reboot.
- [ ] M13-T11: Viết deployment guide.

Deliverable:

- Agent có thể chạy tự động trên Windows.

Acceptance criteria:

- Agent tự khởi động khi user đăng nhập.
- Có thể chạy AI terminal tương tác.
- Không yêu cầu mở port inbound trên máy A.
- Có log và backup.

## M14 – Testing and Documentation

**Mục tiêu:** Kiểm thử toàn hệ thống và hoàn thiện tài liệu.

Tasks:

- [ ] M14-T01: Unit tests.
- [ ] M14-T02: Repository tests.
- [ ] M14-T03: Apps Script API tests.
- [ ] M14-T04: Agent HTTP integration tests.
- [ ] M14-T05: Terminal Manager tests.
- [ ] M14-T06: Claude integration tests.
- [ ] M14-T07: Codex integration tests.
- [ ] M14-T08: Session lifecycle tests.
- [ ] M14-T09: Output synchronization tests.
- [ ] M14-T10: Security tests.
- [ ] M14-T11: Network interruption tests.
- [ ] M14-T12: Restart and recovery tests.
- [ ] M14-T13: End-to-end tests.
- [ ] M14-T14: User guide.
- [ ] M14-T15: Troubleshooting guide.

Deliverable:

- Bản MVP hoàn chỉnh.
- Tài liệu cài đặt và sử dụng.
- Bộ test cơ bản.

Acceptance criteria:

- Claude Code hoạt động end-to-end.
- Codex hoạt động end-to-end.
- Sidebar điều khiển được session.
- Output hiển thị đúng.
- Hệ thống phục hồi sau mất mạng.
- Không cần Google Cloud Service riêng.

---

# 6. Recommended Project Structure

## 6.1. Python Agent

```text
remote-ai-controller/
│
├── src/
│   └── remote_ai/
│       ├── main.py
│       ├── core/
│       │   ├── agent.py
│       │   ├── dispatcher.py
│       │   └── lifecycle.py
│       │
│       ├── providers/
│       │   ├── base.py
│       │   ├── claude/
│       │   │   └── provider.py
│       │   └── codex/
│       │       └── provider.py
│       │
│       ├── terminal/
│       │   ├── manager.py
│       │   └── process.py
│       │
│       ├── transport/
│       │   ├── apps_script_client.py
│       │   ├── protocol.py
│       │   └── retry.py
│       │
│       ├── storage/
│       │   ├── database.py
│       │   ├── models.py
│       │   ├── repositories/
│       │   └── migrations/
│       │
│       ├── security/
│       │   ├── authentication.py
│       │   └── validator.py
│       │
│       └── utils/
│
├── tests/
├── config/
├── scripts/
├── requirements.txt
├── .env.example
└── README.md
```

## 6.2. Google Apps Script

```text
remote-ai-sheets/
│
├── Code.gs
├── Menu.gs
│
├── Api/
│   ├── WebAppApi.gs
│   ├── SidebarApi.gs
│   └── Response.gs
│
├── Services/
│   ├── CommandService.gs
│   ├── SessionService.gs
│   ├── OutputService.gs
│   ├── HostService.gs
│   └── ApprovalService.gs
│
├── Security/
│   └── Authentication.gs
│
├── Storage/
│   ├── SpreadsheetRepository.gs
│   └── Schema.gs
│
└── UI/
    ├── Sidebar.html
    ├── Styles.html
    └── Scripts.html
```

---

# 7. Python Dependencies

| Package | Purpose |
|---|---|
| requests hoặc httpx | HTTPS communication với Apps Script |
| pywinpty | Windows terminal / ConPTY |
| aiosqlite | SQLite async |
| pydantic | Data validation |
| pydantic-settings | Configuration |
| pyyaml | YAML configuration |
| structlog | Structured logging |
| pytest | Unit testing |
| pytest-asyncio | Async testing |
| ruff | Linting và formatting |

Không cần:

- google-api-python-client
- google-auth
- google-auth-httplib2
- Service Account JSON credentials

---

# 8. Important Technical Constraints

## 8.1. Apps Script limitations

Apps Script không phải backend server chuyên dụng.

Cần thiết kế để tránh:

- Quá nhiều request.
- Quá nhiều lần ghi Spreadsheet.
- Request payload quá lớn.
- Thời gian thực thi vượt giới hạn.
- Polling chồng nhau.
- Quá nhiều execution đồng thời.

Giải pháp:

- Batch read/write.
- Giới hạn output mỗi batch.
- Có sequence number.
- Có checkpoint.
- Có exponential backoff.
- Có giới hạn số command xử lý mỗi lần poll.

## 8.2. Command consistency

Google Sheets không hỗ trợ transaction và atomic compare-and-swap như database chuyên dụng.

Vì vậy:

- Chỉ có một Python Agent xử lý mỗi `host_id`.
- SQLite là nơi quyết định trạng thái thực thi.
- Command phải có UUID.
- Có idempotency key.
- Có claim owner.
- Có timeout và expiration.
- Không retry mù các lệnh có thể đã được thực thi.

## 8.3. Windows terminal

Claude Code cần môi trường terminal tương tác phù hợp.

Codex App Server cần giao tiếp JSON-RPC qua stdio.

Không nên ép cả hai provider dùng chung một cách giao tiếp nếu protocol khác nhau.

## 8.4. Security

- Không mở inbound port trên Windows.
- Chỉ Agent chủ động gọi Apps Script Web App qua HTTPS.
- Giới hạn project directory.
- Không cho phép command tùy ý từ Sidebar.
- Không bỏ qua permission system của Claude Code hoặc Codex.
- Bảo vệ shared secret.
- Không expose API endpoint chứa thông tin nhạy cảm.

---

# 9. MVP Development Priority

Thứ tự triển khai đề xuất:

| Priority | Milestone | Mục tiêu |
|---|---|---|
| P0 | M01 | Project foundation |
| P0 | M02 | Apps Script Web App |
| P0 | M03 | SQLite |
| P0 | M04 | Agent Core |
| P0 | M05 | Terminal Manager |
| P0 | M06 | Claude Code |
| P1 | M07 | Codex |
| P1 | M08 | Session Management |
| P1 | M09 | Sidebar UI |
| P1 | M10 | Output Sync |
| P1 | M11 | Security |
| P1 | M12 | Recovery |
| P1 | M13 | Deployment |
| P1 | M14 | Testing |

MVP có thể chia thành hai giai đoạn:

**MVP 1:**

- Apps Script Web App.
- Python Agent.
- SQLite.
- Claude Code.
- Sidebar.
- Prompt và output.
- Interrupt / terminate.

**MVP 2:**

- Codex.
- Multi-session.
- Approval.
- Recovery.
- Full security.
- Deployment hoàn chỉnh.

---

# 10. Definition of Done

Một task chỉ được xem là hoàn thành khi:

1. Code đã được triển khai.
2. Có validation và error handling.
3. Có logging phù hợp.
4. Có test nếu task cần test.
5. Không hardcode secret.
6. Có tài liệu nếu thay đổi ảnh hưởng đến cách cài đặt hoặc sử dụng.
7. Đáp ứng acceptance criteria của task.

Toàn dự án được xem là hoàn thành khi có thể:

- Mở Google Sheets trên máy B.
- Mở Sidebar.
- Chọn project trên máy A.
- Tạo Claude hoặc Codex session.
- Gửi prompt.
- Nhận output.
- Gửi input bổ sung.
- Interrupt hoặc terminate.
- Theo dõi trạng thái session.
- Khôi phục hoạt động sau khi Agent mất kết nối hoặc restart.

**Final architecture constraint:** Không sử dụng Google Cloud Project riêng, Service Account, Google Sheets API hoặc dịch vụ backend/database trả phí của Google Cloud. Google Apps Script Web App và Spreadsheet Service là lớp giao tiếp duy nhất giữa Google Sheets và Python Agent.