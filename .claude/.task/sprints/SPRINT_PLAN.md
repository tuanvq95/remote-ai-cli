# Sprint Plan – Remote AI Controller (cá nhân)

**Chốt ngày:** 2026-12-29
**Nguồn:** [main.md](../main.md) v3.0

## Tổng quan

| Sprint | Mục tiêu | Phụ thuộc | Kết quả nhìn thấy được |
|---|---|---|---|
| S0 | Thử các điểm rủi ro | — | Biết chắc làm được hay không |
| S1 | Sửa lỗi lõi | — (song song S0) | Lõi Agent đáng tin |
| S2 | Trang tính và Web App | S0 | Gõ lệnh, thấy trạng thái "chờ" |
| S3 | Nối Agent với Claude | S1, S2 | **Bản dùng được đầu tiên** |
| S4 | Codex và duyệt lệnh | S3 | Đủ chức năng |
| S5 | Ổn định và triển khai | S4 | Chạy hằng ngày |

Sprint chỉ đóng khi đạt Exit. Test pass mà chưa chạy thật không tính là xong (với S2 trở đi).

## S0 – Thử rủi ro

- [ ] S0-1 Commit test đang untracked và tài liệu mới
- [ ] S0-2 Deploy thử Web App, POST từ máy A, đo độ trễ
- [ ] S0-3 Thử `onEdit` + `LockService`: chuyển lệnh và đổi session
- [ ] S0-4 Thử Claude headless xin phép và nhận trả lời (chưa được chứng minh)
- [ ] S0-5 Xác định các chế độ quyền của Claude và Codex cho `/mode`

**Exit:** có kết quả S0-2 đến S0-5. Nếu S0-4 không làm được thì `/ok`, `/no` chỉ áp dụng cho Codex, Claude giới hạn bằng chế độ quyền.

## S1 – Sửa lỗi lõi ✅ (2026-12-29, chưa commit theo yêu cầu)

- [x] S1-1 Tách interface transport khỏi `AgentCore` — `transport.py`: Protocol + `SheetsAPIAdapter` (legacy, đến khi thay bằng Apps Script ở S3)
- [x] S1-2 Dự án và thư mục cho phép đọc từ config máy A (B1) — `projects.py` + `ProjectConfig`; sheet/payload không thêm được project; config.yaml khai báo `projects:`
- [x] S1-3 So sánh đường dẫn theo thư mục (B6) — `paths.path_under_root`; bỏ override `cwd` từ payload (working dir chỉ lấy từ project row)
- [x] S1-4 Vòng lặp không bị chặn khi chờ duyệt (B4) — lệnh nhạy cảm park ở `WAITING_APPROVAL`; `resume_pending_approvals()` chạy theo nhịp loop; approval không còn tạo 2 lần
- [x] S1-5 Chỉ một đường ghi output (B7) — xóa `OutputWriter` (2 đường, dupes khi shutdown); events table là buffer duy nhất
- [x] S1-6 Resume Claude từ `provider_session_id` (B8) — `start(resume=...)` + `SessionManager._resume` tự resume lần dùng đầu sau restart; đóng được session lỗi (B9) — `count_live` bỏ CLOSED/ERROR
- [x] S1-7 Lock SQLite khi nhiều thread (B10) — `threading.RLock` quanh mọi thao tác + migration cột `waiting_approval`

**Kiểm chứng:** pytest **121/121** (7 test mới trong `test_s1_fixes.py`) · mypy strict **clean** · ruff check/format **clean** · không commit.

## S2 – Trang tính và Web App ✅ code (2026-12-29, chưa deploy thật)

Thay thế hoàn toàn `Code.gs` + `Sidebar.html` bằng bộ file `.js` theo kiến trúc v3.0:

- [x] S2-1 `doPost` với `sync`, `claim`; kiểm tra token (constant-time, token trong Script Properties, không log) — `WebAppApi.js`
- [x] S2-2 Hàm setup (`RAI > setup`) dựng sheet `_data` ẩn + 3 view (SESSION/Lệnh/Duyệt) + sheet "Điều khiển" ô nhập B2; sinh token in ra log — `Setup.js`
- [x] S2-3 `onEdit`: ô nhập B2 → tạo command row (row_id, lock qua DataStore, chống double-trigger) — `OnEdit.js`
- [x] S2-4 View session list (bên trái) + view lệnh (giữa) + escape công thức + giới hạn 45k ký tự — `Views.js`, `Config.safeText`
- [x] S2-5 Lệnh hệ thống parse được (`/help`…`/no`), lệnh lạ đánh dấu `unknown` để agent báo lỗi — `Config.parseCommand`
- [x] S2-6 Xóa `Code.gs` + `Sidebar.html`; menu "RAI" mới thay menu "Remote AI" cũ
- [x] S2-7 Test Node cho logic thuần (`appsscript/tests/`): 10/10 pass (safeText, parseCommand, token, doPost)

**Còn lại để đóng S2 (cần bạn):** làm theo [docs/appsscript-deploy.md](../../docs/appsscript-deploy.md): dán code, chạy setup, deploy Web App, kiểm tra token đúng/sai, đo độ trễ POST.

**Kiểm chứng:** node --test **10/10** · pytest Python **121/121** không đổi · không commit.

## S3 – Nối Agent với Claude ✅ code (2026-12-29, chưa chạy thật)

- [x] S3-1 [apps_script_client.py](../../src/remote_ai_cli/apps_script_client.py): redirect tự follow, timeout, backoff exponential (chỉ retry 5xx/mạng; 4xx và lỗi ứng dụng là final), lock chống chồng request, giới hạn 900KB
- [x] S3-2 [transport_apps_script.py](../../src/remote_ai_cli/transport_apps_script.py): sync lệnh/output/session/heartbeat; mirror gom batch; decode lệnh gõ của máy B (`classify_typed`); chống trùng nhờ command_id + idempotency SQLite có sẵn
- [x] S3-3 Polling thích ứng trong `AgentCore._current_poll_interval`: busy 4s / idle 25s / deep-idle 60s (cấu hình được)
- [x] S3-4 Dispatch: prompt thường → SEND_PROMPT; `/new` → CREATE_SESSION; `/projects`, `/help` trả lời qua event stream; lệnh lạ → FAILED với thông báo tiếng Việt
- [x] S3-5 `/status`, `/stop`, `/end`, `/resume`, `/mode`, `/ok`, `/no`, `/open <số>` — target session = session cập nhật gần nhất, `/open` đổi target
- [x] S3-6 `permission_mode`/`allowed_tools`/`approval_policy` đã cấu hình được từ S1; `/mode` từ sheet chỉ ghi yêu cầu (an toàn: không cho xa vượt mức máy A)
- [x] S3-7 `.env.example` + `config.yaml` chuyển sang `RAI_WEBAPP_URL`/`RAI_AGENT_TOKEN`; mode Sheets API cũ giữ làm fallback đến khi deploy thật xác nhận (xóa sau smoke test)

**Test mới:** [test_s3_transport.py](../../tests/test_s3_transport.py) (24 test): classify, decode, batch mirror, cap output, client retry/4xx/app-error/payload-size, dispatch control qua AgentCore.

**Kiểm chứng:** pytest **145/145** · mypy strict **clean** · ruff check/format **clean** · không commit.

**Còn lại để đóng S3 (cần bạn):** deploy Apps Script (S2) → điền `.env` → chạy agent thật → smoke test từ Sheet: `/new`, prompt, thấy output, `/stop`, `/end`.

## S4 – Codex và duyệt lệnh ✅ code (2026-12-29, chưa chạy CLI thật)

- [x] S4-1 Codex gửi/ngắt/đóng/resume: adapter có sẵn từ S6 cũ (thread/start, turn/start, turn/interrupt, thread/resume, resume id truyền qua `start(resume=...)` từ S1-6); test adapter 13 test có sẵn
- [x] S4-2 **B5 đã sửa:** approval giữa turn của provider giờ tạo approvals row (`create_provider_request`, cột `provider_approval_id` + migration); `/ok` `/no` trả lời provider (accept/decline) **và** ghi quyết định lên row + audit + mirror sheet; một request không tạo 2 row
- [x] S4-3 `/ok`, `/no` cho Claude: `resolve_approval` của Claude là no-op (quyền do `permission_mode` quyết) — row + audit vẫn ghi; hỗ trợ thật cần spike S0-4 (chưa làm)
- [x] S4-4 Test isolation 2 session: approval và prompt không lẫn nhau

**Test mới:** [test_s4_approvals.py](../../tests/test_s4_approvals.py) (5 test): row được tạo, /ok trả lời provider, /no từ chối, idempotent, 2 session không cross-talk.

**Kiểm chứng:** pytest **150/150** · mypy strict **clean** · ruff check/format **clean** · không commit.

**Còn lại để đóng S4 (cần bạn):** `codex login` + `claude login` → chạy thật: prompt buộc dùng command với `approval_policy: on-request`, duyệt bằng `/ok` và `/no` từ Sheet; smoke test Claude (S0-4).

## S5 – Ổn định và triển khai ✅ code (2026-12-29, chưa deploy thật)

- [x] S5-1 Test mất mạng/restart: [test_s5_recovery.py](../../tests/test_s5_recovery.py) (5 test) — offline→online recovery với backoff 1s/2s, single-flight không chồng request, retry không chạy trùng lệnh, claimed/parked lệnh crash → FAILED khi boot, session sống → ERROR (resume phải explicit)
- [x] S5-2 Lệnh chưa rõ kết quả không tự chạy lại: boot fail cả CLAIMED lẫn WAITING_APPROVAL (đã có test); reboot thật vẫn cần kiểm tra tay
- [x] S5-3 Task Scheduler/log rotation/backup: scripts có sẵn từ S7 cũ; `install.ps1` + `health-check.ps1` cập nhật theo `.env` mới (kiểm tra RAI_WEBAPP_URL/RAI_AGENT_TOKEN + ping Web App); health-check chạy thật, báo đúng khi chưa cài
- [x] S5-4 Dọn lịch sử: retention `output_retention_days: 7` đã có từ S1 (purge SQLite + sheet, rate-limit 1 lần/ngày); đo quota 24h cần chạy thật
- [x] S5-5 Docs viết lại theo v3.0: README, installation, user-guide, troubleshooting; xóa `manual-setup.md` + `sheets-schema.md` (kiến trúc cũ)

**Fix kèm theo:** `apps_script_client` bắt cả `TimeoutError`/`OSError` (trước chỉ bắt `RequestException` — socket reset sẽ thoát retry).

**Kiểm chứng:** pytest **155/155** · mypy strict **clean** · ruff check/format **clean** · không commit.

**Còn lại để đóng S5 (cần bạn):** deploy thật + reboot máy A kiểm tra auto-start + chạy 24h đo quota.

## S6 – Sửa lỗi sau review ✅ code (2026-12-29, chưa chạy thật)

- [x] S6-1 Khớp giao thức Sheet ↔ Agent; session đang mở do Sheet giữ, lệnh mang `session_id`
- [x] S6-2 Đồng bộ session và approval lên Sheet; chống double-trigger theo cửa sổ 2s
- [x] S6-3 Giao diện một sheet 3 vùng theo main.md §3, lệnh mẫu, ghi chú, chia dòng trả lời
- [x] S6-4 Bảo mật: whitelist khi resume, `approve_actions` cho lệnh gõ, không chạy ngoài thư mục dự án, không log token
- [x] S6-5 Codex: kiểu `id` khi duyệt, output không lặp, hết hạn duyệt thì từ chối, resume giữ sandbox
- [x] S6-6 Gửi lại không trùng, giữ hàng đợi khi mất mạng, purge cả phía Sheet, `/mode` thật
- [x] S6-7 Contract test Apps Script ↔ Agent (`tests/test_contract.py`)

**Còn lại:** S0-2…S0-5 và toàn bộ mục "cần bạn" của S2–S5 (deploy, CLI thật).

## Lỗi trong code hiện tại

| ID | Lỗi | Task |
|---|---|---|
| B1 | Danh sách dự án không được nạp vào SQLite | S1-2 |
| B2 | Trạng thái lệnh không ghi về Sheet | S3-2 (viết lại) |
| B3 | Session không được đồng bộ lên Sheet | S3-2 (viết lại) |
| B4 | Chờ duyệt chặn vòng lặp chính | S1-4 |
| B5 | Codex approval không được ghi lại | S4-2 |
| B6 | Kiểm tra thư mục cho phép bị lọt | S1-3 |
| B7 | Output ghi 2 đường | S1-5 |
| B8 | Không resume được sau restart | S1-6, S4-1 |
| B9 | Session lỗi không đóng được | S1-6 |
| B10 | SQLite không lock | S1-7 |

## Giữ lại từ code cũ

SQLite, repositories, provider adapter, session manager, approval manager, PowerShell scripts.
