# Remote AI Controller – Development Plan

**Version:** 1.0  
**Platform:** Windows + Google Sheets  
**Architecture:** Python Agent + Google Apps Script Sidebar + SQLite  
**AI Providers:** Claude Code + Codex CLI  
**Communication:** Google Sheets API v4  
**Development approach:** Incremental / Milestone-based

---

## 1. Project Objective

Xây dựng hệ thống Remote AI Controller cho phép điều khiển các AI coding agent đang chạy trên máy A thông qua Google Sheets Sidebar trên máy B.

### 1.1. Main Objectives

- Điều khiển Claude Code và Codex CLI từ xa.
- Không cần truy cập trực tiếp máy A.
- Tạo và quản lý nhiều AI session.
- Gửi prompt vào session đang chạy.
- Theo dõi terminal output gần thời gian thực.
- Interrupt hoặc terminate session.
- Lưu lịch sử session và command.
- Tự động khởi động Python Agent khi Windows khởi động.
- Hỗ trợ khôi phục trạng thái sau khi mất kết nối.

### 1.2. System Architecture

| Component | Technology | Responsibility |
|---|---|---|
| Remote UI | Google Sheets Sidebar | Remote control interface |
| UI Backend | Google Apps Script | Command creation and data retrieval |
| Communication | Google Sheets API v4 | Command queue and event synchronization |
| Agent | Python 3.11+ | Main controller |
| Terminal | Windows ConPTY / pywinpty | Process management |
| Claude Provider | Claude Code CLI | AI execution |
| Codex Provider | Codex App Server | AI execution |
| Local Storage | SQLite | Persistent state |
| Deployment | Windows Task Scheduler | Background execution |

---

## 2. Development Milestones

| ID | Milestone | Priority | Deliverable |
|---|---|---|---|
| M01 | Project Foundation | Critical | Project structure and configuration |
| M02 | Google Sheets Integration | Critical | A/B communication |
| M03 | Local Database | Critical | SQLite persistence |
| M04 | Agent Core | Critical | Background worker |
| M05 | Terminal Manager | Critical | Managed terminal |
| M06 | Claude Integration | High | Claude session management |
| M07 | Codex Integration | High | Codex session management |
| M08 | Session Management | High | Multi-session support |
| M09 | Apps Script Sidebar | High | Remote control UI |
| M10 | Output Synchronization | High | Near real-time output |
| M11 | Security and Approval | High | Permission management |
| M12 | Recovery and Reliability | High | Fault tolerance |
| M13 | Deployment | Medium | Windows auto-start |
| M14 | Testing and Documentation | High | Release-ready MVP |

---

# 3. Detailed Task Backlog

## M01 – Project Foundation

**Objective:** Khởi tạo cấu trúc project và môi trường phát triển.

### Tasks

- [ ] Tạo repository `remote-ai-controller`.
- [ ] Tạo Python project structure.
- [ ] Tạo Apps Script project structure.
- [ ] Thiết lập Python virtual environment.
- [ ] Thiết lập dependency management.
- [ ] Tạo `.env.example`.
- [ ] Tạo `config.yaml`.
- [ ] Thiết lập logging.
- [ ] Thiết lập code formatting và linting.
- [ ] Tạo README.md.

### Deliverables

- Python project khởi chạy được.
- Apps Script project có cấu trúc chuẩn.
- Cấu hình môi trường development hoàn chỉnh.

### Acceptance Criteria

- Python application khởi động thành công.
- Configuration được load đúng.
- Logging hoạt động.
- Không commit credential vào Git.

---

## M02 – Google Sheets Integration

**Objective:** Thiết lập giao tiếp giữa máy A và Google Sheets.

### Tasks

- [ ] Tạo Google Cloud Project.
- [ ] Enable Google Sheets API.
- [ ] Tạo Service Account.
- [ ] Cấu hình credential trên Windows.
- [ ] Tạo Google Spreadsheet.
- [ ] Tạo các sheet:
  - [ ] HOSTS
  - [ ] PROJECTS
  - [ ] SESSIONS
  - [ ] COMMANDS
  - [ ] OUTPUT
  - [ ] APPROVALS
  - [ ] CONFIG
- [ ] Implement `SheetsClient`.
- [ ] Implement batch read.
- [ ] Implement batch write.
- [ ] Implement command reader.
- [ ] Implement output writer.
- [ ] Implement retry và exponential backoff.
- [ ] Implement connection health check.

### Deliverables

- Python có thể đọc và ghi Google Sheets.
- Command queue hoạt động.
- Output có thể đồng bộ về Sheet.

### Acceptance Criteria

- Máy A đọc được command do máy B tạo.
- Máy A cập nhật được trạng thái command.
- Máy A ghi được output.
- API lỗi có thể retry.
- Không tạo request riêng cho từng output chunk.

---

## M03 – Local Database

**Objective:** Xây dựng persistent storage bằng SQLite.

### Tasks

- [ ] Implement database connection.
- [ ] Implement database migrations.
- [ ] Tạo bảng HOSTS.
- [ ] Tạo bảng PROJECTS.
- [ ] Tạo bảng SESSIONS.
- [ ] Tạo bảng COMMANDS.
- [ ] Tạo bảng EVENTS.
- [ ] Tạo bảng APPROVALS.
- [ ] Tạo bảng SYNC_CHECKPOINTS.
- [ ] Implement Session Repository.
- [ ] Implement Command Repository.
- [ ] Implement Event Repository.
- [ ] Implement transaction handling.
- [ ] Implement database backup.

### Deliverables

SQLite database hoạt động và lưu trữ được trạng thái Agent.

### Acceptance Criteria

- Dữ liệu tồn tại sau khi restart.
- Không tạo command trùng.
- Event sequence không bị trùng trong cùng session.
- Database có thể backup và restore.

---

## M04 – Agent Core

**Objective:** Xây dựng Python Agent chạy nền.

### Tasks

- [ ] Implement Agent Bootstrap.
- [ ] Implement Agent Lifecycle.
- [ ] Implement Command Polling Loop.
- [ ] Implement Command Dispatcher.
- [ ] Implement Command Validator.
- [ ] Implement Host Registration.
- [ ] Implement Heartbeat.
- [ ] Implement Session Monitor.
- [ ] Implement Output Sync Loop.
- [ ] Implement graceful shutdown.
- [ ] Implement reconnect handling.
- [ ] Implement command idempotency.
- [ ] Implement worker health monitoring.

### Deliverables

Python Agent có thể chạy liên tục và nhận command từ Google Sheets.

### Acceptance Criteria

- Agent tự đăng ký HOST.
- Agent cập nhật heartbeat.
- Agent nhận command theo polling.
- Command được claim trước khi thực thi.
- Command được lưu vào SQLite.
- Agent không chết khi Google API tạm thời lỗi.

---

## M05 – Terminal Manager

**Objective:** Xây dựng hệ thống quản lý terminal/process trên Windows.

### Tasks

- [ ] Research Windows ConPTY.
- [ ] Implement Windows PTY adapter.
- [ ] Implement Terminal Manager.
- [ ] Implement process creation.
- [ ] Implement working directory.
- [ ] Implement stdout reader.
- [ ] Implement stderr reader.
- [ ] Implement stdin writer.
- [ ] Implement Ctrl+C.
- [ ] Implement process termination.
- [ ] Implement process status monitoring.
- [ ] Implement output buffering.
- [ ] Implement terminal cleanup.
- [ ] Implement process crash detection.

### Deliverables

Terminal Manager có thể quản lý các terminal độc lập.

### Acceptance Criteria

- Tạo terminal mới.
- Thực thi command.
- Đọc được stdout/stderr.
- Gửi input vào terminal.
- Interrupt đúng process.
- Đóng một terminal không ảnh hưởng terminal khác.
- Phát hiện process bị crash.

---

## M06 – Claude Code Integration

**Objective:** Tích hợp Claude Code vào hệ thống.

### Tasks

- [ ] Implement Claude Provider Adapter.
- [ ] Implement Claude process launcher.
- [ ] Implement Claude session creation.
- [ ] Implement interactive PTY integration.
- [ ] Implement prompt input.
- [ ] Implement output capture.
- [ ] Implement status detection.
- [ ] Implement interrupt.
- [ ] Implement session close.
- [ ] Implement permission handling.
- [ ] Implement provider session ID persistence.
- [ ] Implement session resume investigation.

### Deliverables

Claude Code có thể được điều khiển từ Python Agent.

### Acceptance Criteria

- Tạo Claude session.
- Gửi prompt đầu tiên.
- Nhận output.
- Gửi prompt tiếp theo vào cùng session.
- Interrupt được phiên đang chạy.
- Có thể tạo nhiều Claude session độc lập.

---

## M07 – Codex Integration

**Objective:** Tích hợp Codex CLI thông qua Codex App Server.

### Tasks

- [ ] Research Codex App Server protocol.
- [ ] Implement Codex process launcher.
- [ ] Implement JSON-RPC client.
- [ ] Implement initialization handshake.
- [ ] Implement thread creation.
- [ ] Implement thread resume.
- [ ] Implement turn start.
- [ ] Implement turn interrupt.
- [ ] Implement event reader.
- [ ] Implement approval handling.
- [ ] Implement status synchronization.
- [ ] Implement provider session persistence.
