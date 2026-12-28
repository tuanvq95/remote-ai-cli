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

### Deliverables

Codex có thể được điều khiển từ Python Agent.

### Acceptance Criteria

- Khởi chạy Codex App Server.
- Tạo thread.
- Gửi prompt.
- Nhận event và output.
- Interrupt turn.
- Tiếp tục thread.
- Quản lý nhiều thread độc lập.

---

## M08 – Session Management

**Objective:** Quản lý nhiều Claude/Codex session trên cùng máy A.

### Tasks

- [ ] Implement Session Manager.
- [ ] Implement Session Registry.
- [ ] Implement session creation.
- [ ] Implement session selection.
- [ ] Implement session status.
- [ ] Implement session metadata.
- [ ] Implement session title.
- [ ] Implement session close.
- [ ] Implement provider session mapping.
- [ ] Implement working directory validation.
- [ ] Implement maximum session limit.
- [ ] Implement session history.

### Deliverables

Session Manager quản lý được nhiều AI session.

### Acceptance Criteria

- Chạy đồng thời Claude và Codex.
- Chuyển đổi giữa các session.
- Không gửi nhầm prompt sang session khác.
- Đóng một session không ảnh hưởng session còn lại.
- Session được lưu vào SQLite.

---

## M09 – Google Sheets Sidebar

**Objective:** Xây dựng giao diện điều khiển trên Google Sheets.

### Tasks

- [ ] Implement Apps Script menu.
- [ ] Implement Sidebar launcher.
- [ ] Implement Sidebar HTML.
- [ ] Implement Liquid Glass-inspired UI.
- [ ] Implement host status.
- [ ] Implement provider selector.
- [ ] Implement project selector.
- [ ] Implement session selector.
- [ ] Implement create session.
- [ ] Implement prompt input.
- [ ] Implement send button.
- [ ] Implement interrupt button.
- [ ] Implement terminate button.
- [ ] Implement session list.
- [ ] Implement error notifications.
- [ ] Implement connection indicator.

### Deliverables

Remote control UI hoạt động trong Google Sheets Sidebar.

### Acceptance Criteria

- Mở Sidebar từ Google Sheets.
- Xem host status.
- Chọn Claude/Codex.
- Chọn project.
- Tạo session.
- Gửi prompt.
- Interrupt và terminate session.

---

## M10 – Output Synchronization

**Objective:** Hiển thị terminal output gần thời gian thực.

### Tasks

- [ ] Implement event envelope.
- [ ] Implement event sequence.
- [ ] Implement output chunking.
- [ ] Implement output batching.
- [ ] Implement SQLite event buffer.
- [ ] Implement Sheets output synchronization.
- [ ] Implement incremental output retrieval.
- [ ] Implement Sidebar output renderer.
- [ ] Implement auto-scroll.
- [ ] Implement ANSI formatting support.
- [ ] Implement output history pagination.
- [ ] Implement duplicate event detection.
- [ ] Implement output retention policy.

### Deliverables

Terminal viewer hiển thị output theo thời gian thực gần đúng.

### Acceptance Criteria

- Không phải tải lại toàn bộ output.
- Không hiển thị event trùng.
- Không đảo thứ tự sequence.
- Hỗ trợ stdout và stderr.
- Không mất event khi Google Sheets tạm thời offline.

---

## M11 – Security and Approval

**Objective:** Bảo vệ máy A khi nhận lệnh từ xa.

### Tasks

- [ ] Implement project whitelist.
- [ ] Implement command validation.
- [ ] Implement user authorization.
- [ ] Implement approval workflow.
- [ ] Implement sensitive action detection.
- [ ] Implement provider permission configuration.
- [ ] Implement credential protection.
- [ ] Implement audit logging.
- [ ] Implement session access control.
- [ ] Implement command expiration.
- [ ] Implement approval timeout.

### Deliverables

Hệ thống kiểm soát được người dùng và hành động nguy hiểm.

### Acceptance Criteria

- Không chạy project ngoài whitelist.
- Không thực thi command không hợp lệ.
- Thao tác cần duyệt phải có approval.
- Credential không xuất hiện trong Google Sheets.
- Có lịch sử người thực hiện thao tác.

---

## M12 – Recovery and Reliability

**Objective:** Đảm bảo hệ thống hoạt động ổn định khi gặp sự cố.

### Tasks

- [ ] Implement Google API reconnect.
- [ ] Implement network recovery.
- [ ] Implement process crash recovery.
- [ ] Implement stale command detection.
- [ ] Implement heartbeat timeout.
- [ ] Implement SQLite checkpoint recovery.
- [ ] Implement pending output recovery.
- [ ] Implement duplicate command prevention.
- [ ] Implement session state reconciliation.
- [ ] Implement graceful shutdown.
- [ ] Implement log rotation.

### Deliverables

Agent có khả năng phục hồi khi mạng hoặc process gặp lỗi.

### Acceptance Criteria

- Mất mạng không làm mất lịch sử.
- Worker restart không tự chạy lại prompt chưa xác định kết quả.
- Process crash được phát hiện.
- Output chưa đồng bộ được gửi lại.
- Host offline được hiển thị chính xác.

---

## M13 – Windows Deployment

**Objective:** Triển khai Agent trên máy A.

### Tasks

- [ ] Implement installation script.
- [ ] Implement environment setup.
- [ ] Implement configuration setup.
- [ ] Implement credential setup.
- [ ] Implement Task Scheduler registration.
- [ ] Implement startup script.
- [ ] Implement stop script.
- [ ] Implement health check.
- [ ] Implement upgrade procedure.
- [ ] Implement backup procedure.

### Deliverables

Python Agent có thể tự chạy trên máy A mà không cần mở VS Code.

### Acceptance Criteria

- Khởi động cùng Windows.
- Tự restart khi Agent crash.
- Có thể kiểm tra trạng thái.
- Có thể cập nhật phiên bản.
- Không phụ thuộc terminal thủ công.

---

## M14 – Testing and Documentation

**Objective:** Hoàn thiện kiểm thử và tài liệu.

### Tasks

- [ ] Unit tests.
- [ ] Google Sheets integration tests.
- [ ] SQLite integration tests.
- [ ] Terminal Manager tests.
- [ ] Claude integration tests.
- [ ] Codex integration tests.
- [ ] Multi-session tests.
- [ ] Network failure tests.
- [ ] Process crash tests.
- [ ] Output stress tests.
- [ ] Security tests.
- [ ] Installation documentation.
- [ ] User guide.
- [ ] Troubleshooting guide.

### Deliverables

Release-ready MVP.

### Acceptance Criteria

- Tất cả chức năng cốt lõi hoạt động.
- Không gửi nhầm session.
- Không thực thi trùng command.
- Có thể vận hành từ máy B.
- Có tài liệu cài đặt và xử lý lỗi.

---

# 4. Development Priority

## Phase 1 – Communication Foundation

**M01 → M04**

Mục tiêu: Máy A và máy B giao tiếp thành công, Agent hoạt động ổn định.

## Phase 2 – AI Execution

**M05 → M08**

Mục tiêu: Điều khiển Claude và Codex, quản lý nhiều session.

## Phase 3 – Remote Interface

**M09 → M10**

Mục tiêu: Hoàn thiện Google Sheets Sidebar và terminal viewer.

## Phase 4 – Production Readiness

**M11 → M14**

Mục tiêu: Bảo mật, phục hồi, triển khai và kiểm thử.

---

# 5. Critical End-to-End Test Scenarios

| ID | Test Scenario | Expected Result |
|---|---|---|
| E2E-01 | Máy A kết nối Google Sheets | Host ONLINE |
| E2E-02 | Máy B tạo Claude session | Session được tạo |
| E2E-03 | Máy B tạo Codex session | Session được tạo |
| E2E-04 | Gửi prompt cho Claude | Claude nhận prompt |
| E2E-05 | Gửi prompt cho Codex | Codex nhận prompt |
| E2E-06 | Xem terminal output | Output hiển thị |
| E2E-07 | Gửi prompt thứ hai | Cùng session |
| E2E-08 | Interrupt Claude | Claude dừng turn |
| E2E-09 | Interrupt Codex | Codex dừng turn |
| E2E-10 | Chạy nhiều session | Không nhầm session |
| E2E-11 | Mất mạng | Agent giữ trạng thái local |
| E2E-12 | Khởi động lại Agent | Khôi phục trạng thái |
| E2E-13 | Output lớn | Không mất event |
| E2E-14 | Command trùng | Không thực thi hai lần |
| E2E-15 | Project không hợp lệ | Bị từ chối |
| E2E-16 | Approval bị từ chối | Hành động không được tiếp tục |

---

# 6. MVP Release Criteria

Phiên bản MVP chỉ được xem là hoàn thành khi đáp ứng toàn bộ điều kiện sau:

- [ ] Google Sheets Sidebar hoạt động.
- [ ] Máy A kết nối Google Sheets.
- [ ] Python Agent tự khởi chạy.
- [ ] Tạo được Claude session.
- [ ] Tạo được Codex session.
- [ ] Gửi prompt từ máy B.
- [ ] Xem output từ máy B.
- [ ] Gửi prompt tiếp vào đúng session.
- [ ] Interrupt session.
- [ ] Terminate session.
- [ ] Chạy được nhiều session.
- [ ] Lưu lịch sử vào SQLite.
- [ ] Đồng bộ output theo batch.
- [ ] Có heartbeat.
- [ ] Có reconnect.
- [ ] Có project whitelist.
- [ ] Có command idempotency.

---

# 7. Future Enhancements

Các chức năng không thuộc MVP:

- WebSocket transport thay thế Google Sheets polling.
- Hỗ trợ nhiều máy A.
- Hỗ trợ nhiều người điều khiển.
- Thêm OpenCode và các AI CLI khác.
- Quản lý Git branch.
- Xem diff code trực tiếp trên Sidebar.
- Upload/download file.
- Chạy nhiều task song song.
- AI session scheduling.
- Notification khi AI hoàn thành.
- Dashboard thống kê token và chi phí.
- Remote file browser.
- Session sharing.

---

# 8. Final Development Strategy

Thứ tự triển khai bắt buộc:

1. Google Sheets communication.
2. SQLite persistence.
3. Python Agent.
4. Windows Terminal Manager.
5. Claude Adapter.
6. Codex Adapter.
7. Session Manager.
8. Google Sheets Sidebar.
9. Output synchronization.
10. Security and recovery.
11. Windows deployment.
12. End-to-end testing.

**Nguyên tắc:** Hoàn thiện và kiểm thử từng milestone trước khi chuyển sang milestone tiếp theo. Không xây dựng giao diện hoàn chỉnh trước khi xác nhận được command queue và terminal manager hoạt động ổn định.

**Mục tiêu cuối cùng:** Có thể điều khiển Claude Code và Codex CLI trên máy A hoàn toàn từ Google Sheets Sidebar ở máy B, không cần thao tác trực tiếp trên máy A.