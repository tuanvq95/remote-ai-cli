# Sprint Plan – Remote AI Controller (cá nhân)

**Chốt ngày:** 2026-12-29 · **Bổ sung:** 2026-12-30 (S7, S8), 2027-01-01 (S9–S13), 2027-01-02 (S13: giữ giao diện ô)
**Nguồn:** [main.md](../main.md) v3.1

## Tổng quan

| Sprint | Mục tiêu | Phụ thuộc | Kết quả nhìn thấy được |
|---|---|---|---|
| S0 | Thử các điểm rủi ro | — | Biết chắc làm được hay không |
| S1 | Sửa lỗi lõi | — (song song S0) | Lõi Agent đáng tin |
| S2 | Trang tính và Web App | S0 | Gõ lệnh, thấy trạng thái "chờ" |
| S3 | Nối Agent với Claude | S1, S2 | **Bản dùng được đầu tiên** |
| S4 | Codex và duyệt lệnh | S3 | Đủ chức năng |
| S5 | Ổn định và triển khai | S4 | Chạy hằng ngày |
| S6 | Sửa lỗi sau review | S5 | Giao thức và giao diện khớp nhau |
| S7 | Dropdown, cố định 4 dòng, đổi session | S6, S2 đã deploy | Chuyển dự án/session bằng dropdown |
| S8 | Tương đương hành vi CLI | S0-4, S3, S4 | Thấy hành động và duyệt như CLI |
| S9 | Cổng cho All-in-One | S8 | Gửi lệnh, đọc trả lời bằng script thử trên Sheet thật |
| S10 | Cài đặt và nền của tab Claude | — (song song S9) | Thông báo theo từng web, báo kết nối được |
| S11 | Chat trong All-in-One | S9, S10 | **Bản dùng được đầu tiên của tab Claude** |
| S12 | Điều khiển đủ | S11 | Một ngày làm việc không mở Sheet |
| S13 | Google Sheet và All-in-One dùng song song | S9; phần thử với app cần S12 | Dùng riêng từng bên hoặc cả hai, ít request hơn |

Sprint chỉ đóng khi đạt Exit. Test pass mà chưa chạy thật không tính là xong (với S2 trở đi).

## S0 – Thử rủi ro

- [ ] S0-1 Commit test đang untracked và tài liệu mới
- [ ] S0-2 Deploy thử Web App, POST từ AI Server, đo độ trễ
- [ ] S0-3 Thử `onEdit` + `LockService`: chuyển lệnh và đổi session
- [x] S0-4 Thử Claude headless xin phép và nhận trả lời — **làm được** (2026-12-30, Claude Code 2.1.356): thêm `--permission-prompt-tool stdio`, CLI gửi `control_request` `can_use_tool`, trả `control_response` `allow`/`deny`. Đã thử tool `Write`, cả 2 nhánh
- [ ] S0-5 Xác định các chế độ quyền của Claude và Codex cho `/mode`

**Exit:** có kết quả S0-2 đến S0-5. Nếu S0-4 không làm được thì `/ok`, `/no` chỉ áp dụng cho Codex, Claude giới hạn bằng chế độ quyền.

## S1 – Sửa lỗi lõi ✅ (2026-12-29, chưa commit theo yêu cầu)

- [x] S1-1 Tách interface transport khỏi `AgentCore` — `transport.py`: Protocol + `SheetsAPIAdapter` (legacy, đến khi thay bằng Apps Script ở S3)
- [x] S1-2 Dự án và thư mục cho phép đọc từ config AI Server (B1) — `projects.py` + `ProjectConfig`; sheet/payload không thêm được project; config.yaml khai báo `projects:`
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
- [x] S3-2 [transport_apps_script.py](../../src/remote_ai_cli/transport_apps_script.py): sync lệnh/output/session/heartbeat; mirror gom batch; decode lệnh gõ của Client (`classify_typed`); chống trùng nhờ command_id + idempotency SQLite có sẵn
- [x] S3-3 Polling thích ứng trong `AgentCore._current_poll_interval`: busy 4s / idle 25s / deep-idle 60s (cấu hình được)
- [x] S3-4 Dispatch: prompt thường → SEND_PROMPT; `/new` → CREATE_SESSION; `/projects`, `/help` trả lời qua event stream; lệnh lạ → FAILED với thông báo tiếng Việt
- [x] S3-5 `/status`, `/stop`, `/end`, `/resume`, `/mode`, `/ok`, `/no`, `/open <số>` — target session = session cập nhật gần nhất, `/open` đổi target
- [x] S3-6 `permission_mode`/`allowed_tools`/`approval_policy` đã cấu hình được từ S1; `/mode` từ sheet chỉ ghi yêu cầu (an toàn: không cho xa vượt mức AI Server)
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

**Còn lại để đóng S5 (cần bạn):** deploy thật + reboot AI Server kiểm tra auto-start + chạy 24h đo quota.

## S6 – Sửa lỗi sau review ✅ code (2026-12-29, chưa chạy thật)

- [x] S6-1 Khớp giao thức Sheet ↔ Agent; session đang mở do Sheet giữ, lệnh mang `session_id`
- [x] S6-2 Đồng bộ session và approval lên Sheet; chống double-trigger theo cửa sổ 2s
- [x] S6-3 Giao diện một sheet 3 vùng theo main.md §3, lệnh mẫu, ghi chú, chia dòng trả lời
- [x] S6-4 Bảo mật: whitelist khi resume, `approve_actions` cho lệnh gõ, không chạy ngoài thư mục dự án, không log token
- [x] S6-5 Codex: kiểu `id` khi duyệt, output không lặp, hết hạn duyệt thì từ chối, resume giữ sandbox
- [x] S6-6 Gửi lại không trùng, giữ hàng đợi khi mất mạng, purge cả phía Sheet, `/mode` thật
- [x] S6-7 Contract test Apps Script ↔ Agent (`tests/test_contract.py`)

**Còn lại:** S0-2…S0-5 và toàn bộ mục "cần bạn" của S2–S5 (deploy, CLI thật).

## S7 – Dropdown, cố định 4 dòng, đổi session (main.md §3)

- [x] S7-1 Agent gửi danh sách dự án (`project_id`, tên) trong `sync` khi khởi động và khi đổi; Apps Script lưu lại. Hiện **chưa có** dù main.md §4 đã ghi — `apps_script_client.py`, `agent_core.py`, `WebAppApi.js`
- [x] S7-2 Bố cục 4 dòng cố định: tiêu đề cột xuống dòng 4, `FIRST_DATA_ROW = 5`, lệnh hệ thống theo nhóm ở M1:Q4 (thêm cột Q), bảng lệnh mẫu từ dòng 5, gợi ý duyệt ở dòng 3, `HISTORY_LIMIT = 9`; chạy lại setup trên Sheet cũ không mất lệnh mẫu, ghi chú, lịch sử — `Views.js`, `Setup.js`
- [x] S7-3 Dropdown Dự án (B1) và Session (B2) bằng data validation; `onEdit` xử lý chọn; `/open`, `/new` cập nhật ngược lại dropdown — `OnEdit.js`, `Views.js`
- [x] S7-4 Đổi session: xóa vùng lịch sử (nội dung và định dạng) rồi dựng lại; con trỏ về F2 — `Views.js`
- [x] S7-5 Ghi chú đang gõ không bị gán nhầm lệnh khi vùng giữa vừa dựng lại (`onNote_` đang tra theo số dòng hiện tại)
- [x] S7-6 Test Node + contract, cập nhật `docs/user-guide.md`, `docs/appsscript-deploy.md` (gồm bước nâng cấp Sheet đã deploy)

**Ca kiểm thử:**

| Loại | Ca |
|---|---|
| Chính thường | Chọn dự án → danh sách session lọc đúng; chọn session → lịch sử đúng; `/open` → dropdown đổi theo |
| Bất thường | Xóa/dán giá trị lạ vào dropdown; chọn session vừa bị xóa; chọn dự án đã gỡ khỏi config; AI Server tắt (danh sách dự án giữ bản cuối); chọn khi session đang chạy |
| Biên | 0 và 1 session; 10 session; 2 session trùng tên; 0, 9, 10 lệnh; trả lời > 1000 ký tự; đổi từ lịch sử dài sang lịch sử rỗng |

**Code xong 2026-12-30**, mới chạy trên bản giả lập Apps Script, **chưa thử trên Google Sheet thật** (dropdown, ô gộp, con trỏ về F2, độ rộng cột). S7-5 chỉ thu hẹp được: đang gõ dở ghi chú mà lịch sử dịch dòng thì ghi chú vẫn vào lệnh đang nằm ở dòng đó.

**Exit:** trên Sheet thật, cuộn xuống cuối vẫn thấy 4 dòng đầu; đổi qua lại 2 session không sót dòng.

## S8 – Tương đương hành vi CLI (main.md §8)

Kết quả đối chiếu 2026-12-30, **chỉ đọc code, chưa chạy CLI thật**:

| Hành vi CLI | Sheet hiện tại | Kết luận |
|---|---|---|
| Gửi prompt, hỏi tiếp cùng ngữ cảnh | Một process/thread mỗi session | Đạt |
| Gõ tiếp khi đang chạy | Xếp hàng, gửi sau | Đạt (Claude); Codex cần thử |
| Esc ngắt lượt | `/stop` | Đạt |
| Resume hội thoại | `/resume`, tự resume sau restart | Đạt, cần thử thật |
| Trả lời hiện dần | Theo khối, mỗi chu kỳ poll 4–60s | Khác, chấp nhận |
| Thấy tool đang chạy, file đã sửa | Claude: adapter bỏ qua `tool_use`. Codex: log lệnh gửi ở stream `system` nên Sheet lọc mất; `fileChange` không xử lý | **Thiếu** → S8-1 |
| Hỏi quyền trước khi làm | Claude: không truyền kênh trả lời nên tool cần quyền bị **tự động từ chối**; `resolve_approval` không làm gì. Codex: `approval_policy` mặc định `never` | **Thiếu** → S8-2 |
| Lịch sử hội thoại đầy đủ | 50 lệnh gần nhất, xóa sau `output_retention_days: 7` | Khác, chấp nhận (sẽ còn 9 lệnh, S7-2) |
| `/clear`, `/compact`, `/model` | Báo "Lệnh không hợp lệ" | **Thiếu** → S8-4 |
| Xem model, context, chi phí | `/status` không có | Thiếu → S8-4 |

- [x] S8-1 Hiện tóm tắt tool/lệnh/file ở "Trả lời" (1 dòng mỗi hành động, cắt ngắn, không đổ nội dung file)
- [ ] S8-2 **(ưu tiên 1)** Duyệt giữa lượt cho Claude — `claude_provider.py` · *code xong 2026-12-30, Codex mặc định `on-request`; còn thử từ Sheet thật và thử Codex*
  - Thêm `--permission-prompt-tool stdio`; xử lý `control_request` `can_use_tool` thành `approval_request`; `resolve_approval` trả `control_response`
  - Sheet hiện tên tool + lệnh/đường dẫn trước khi `/ok`
  - Ca thử: `/ok`, `/no`, quá hạn (tự từ chối), `/stop` khi đang chờ, 2 yêu cầu liên tiếp, 2 session cùng chờ, agent restart khi đang chờ
  - Đã thử thật qua `AgentCore` (Claude Code 2.1.356): `Write` `/ok` và `/no`, `Bash`, `/stop` khi đang chờ, prompt sau `/stop`, 2 yêu cầu trong một lượt. Mới kiểm bằng test giả lập: quá hạn, `AskUserQuestion`, 2 session, restart. Chưa kiểm: `Edit`. `stdio` không có trong `--help`
  - Đặt hạn chờ riêng cho Claude (đang dùng chung `codex.approval_timeout_seconds`)
  - Chốt `approval_policy` mặc định cho Codex
- [x] S8-3 Hiện dòng "còn N lệnh cũ hơn đã ẩn"
- [x] S8-4 Chốt danh sách lệnh CLI cần hỗ trợ (`/clear`, `/model`, `/compact`, `/status` mở rộng) và thử lệnh nào headless chạy được
- [ ] S8-5 Smoke test từng dòng của bảng trên bằng CLI thật, ghi phiên bản CLI
  - **Claude Code 2.1.356: đạt** qua Apps Script giả lập + agent thật: `/new`, `/model`, prompt, `Write` `/ok`, `Bash` `/no`, `/context`, `/status`, `/compact` (còn nhớ sau nén), `/clear` (quên sau xóa). `/stop` đã thử ở S8-2
  - **Codex 0.180.0: chưa đạt** — mạng máy thử chặn (403, `EX248-02-DL`), mọi lượt gọi model đều lỗi. Tool line, `/model`, `/compact`, duyệt quyền mới kiểm theo schema và test giả lập
  - Chưa thử trên Google Sheet thật

**Exit:** các dòng "bắt buộc" ở main.md §8 đạt trên CLI thật.

## S9–S13 – Điều khiển từ All-in-One Messenger

Thiết kế: [design-aio-chat.md](../design-aio-chat.md). Task chi tiết: [PLAN_S9_S13.md](PLAN_S9_S13.md) (repo này) và `docs/plans/2027-01-01-claude-tab.md` (repo All_Messenger).

**S9 – Cổng cho Client** (remote-ai-cli)
- [x] S9-1 Mã riêng cho Client
- [x] S9-2 `view`: đọc hội thoại theo phần thay đổi
- [x] S9-3 `submit`: gửi lệnh, chống trùng, duyệt đúng yêu cầu
- [x] S9-4 Lệnh không treo sau khi AI Server khởi động lại
- [x] S9-5 Hướng dẫn deploy và script gửi thử
- [ ] S9-6 Chạy thật *(cần bạn)* · S9-1…S9-5 xong 2027-01-01, mới chạy trên bản giả lập Apps Script. Ghi thời gian trung bình của `view` không đổi / có đổi vào đây: … / …

**S10 – Cài đặt và nền của tab** (All_Messenger)
- [ ] S10-1 Nút thông báo theo từng web, mặc định tắt
- [ ] S10-2 Chỉ chèn script thông báo khi được bật
- [ ] S10-3 Cấu hình và kết nối Web App
- [ ] S10-4 Tab Claude, đổi tên và logo, kiểm tra kết nối

**S11 – Chat** (All_Messenger)
- [ ] S11-1 Chỉ hỏi Sheet khi có việc đang chờ
- [ ] S11-2 Trạng thái và hiển thị an toàn
- [ ] S11-3 Giao diện chat, sáng/tối
- [ ] S11-4 Chạy thật *(cần bạn)*

**S12 – Điều khiển đủ** (All_Messenger)
- [ ] S12-1 Duyệt và dừng
- [ ] S12-2 Lệnh `/`, model, chế độ
- [ ] S12-3 Thông báo khi không xem tab
- [ ] S12-4 Chạy thật, tài liệu *(cần bạn)*

**S13 – Google Sheet và All-in-One dùng song song** (remote-ai-cli)
- [ ] S13-1 Gộp tín hiệu "còn sống" vào request hỏi lệnh
- [ ] S13-2 Test hai Client dùng riêng và dùng chung
- [ ] S13-3 Tài liệu cho ba cách dùng
- [ ] S13-4 Chạy thật *(cần bạn)*

Giao diện ô được giữ lại, nên Exit của S7 và các ca S8-2, S8-5 trên Google Sheet thật vẫn phải đạt. Chúng được kiểm trong S13-4 (cách 1, chỉ dùng Sheet).

## S14 – Cửa sổ quản lý trên AI Server ✅ code (2027-01-02)

Cửa sổ Windows bằng tkinter, mở bằng `manager.cmd`. Đã cân nhắc trang web cục bộ (phải mở cổng) và menu PowerShell (vẫn như gõ lệnh).

- [x] S14-1 Bật, tắt, khởi động lại; trạng thái đọc từ khóa `data/agent.lock` và lần đồng bộ cuối
- [x] S14-2 Thêm, bỏ dự án trong `config.yaml`, giữ nguyên chú thích
- [x] S14-3 Session: tạo, mở tiếp, dừng lượt, đóng. Lệnh đi qua bảng `commands` của SQLite (id `local-…`), không mở cổng mạng, không cần duyệt
- [x] S14-4 Mở tiếp session Claude có sẵn trên máy; chỉ cửa sổ quản lý làm được, Client thì không
- [x] S14-5 Số token Claude theo ngày, dự án, session
- [x] S14-6 Phần trăm và giờ reset của hạn mức Claude (5 giờ, tuần), hỏi qua `get_usage` của Claude CLI, không tốn token
- [x] S14-7 Icon cho cửa sổ quản lý
- [ ] S14-8 Số liệu Codex
- [x] S14-9 `/delete`: xóa hẳn session ở app, Sheet và SQLite, giữ file của Claude/Codex. SQLite chỉ còn mã session với trạng thái `DELETED` để báo lại cho Sheet sau khi agent khởi động lại

## Đã chốt (2026-12-30)

- Lệnh hệ thống chia 5 nhóm vào cột M–Q, nằm trong 4 dòng cố định.
- Chọn dự án: lọc session và mở session gần nhất.
- Lịch sử: mới nhất ở trên, hiện 9 lệnh, dữ liệu giữ 7 ngày.
- **Thứ tự làm: S8-2 trước S7**, vì hiện Claude bị từ chối quyền nên không làm được việc.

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
