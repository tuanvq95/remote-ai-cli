# REMOTE AI CONTROLLER

**Version:** 3.1 (bản cá nhân, giao diện trang tính)
**Bản trước:** [main.v2.md](main.v2.md)
**Thay đổi 3.1 (2026-12-30):** dropdown chọn dự án/session, cố định 4 dòng đầu, nạp lại lịch sử khi đổi session, đối chiếu hành vi CLI (§8). Chưa code, xem sprint S7–S8.

**Tên gọi:** *AI Server* là máy chạy agent, Claude và Codex. *Client* là nơi điều khiển. Tài liệu này mô tả Client là Google Sheet, dùng độc lập được; Client thứ hai là All-in-One Messenger, không bắt buộc, xem [design-aio-chat.md](design-aio-chat.md).

## 1. Mục tiêu

Một người dùng điều khiển Claude Code và Codex trên AI Server (Windows) từ Client, chỉ bằng một Google Sheet cá nhân.

- Client chỉ cần trình duyệt.
- Giao diện nhìn như một trang tính bình thường: không sidebar, không menu riêng, không nút bấm, không màu mè.
- Thao tác là gõ vào ô rồi Enter, hoặc chọn dự án/session ở 2 ô dropdown.

## 2. Kiến trúc

```text
Client: Google Sheet  <-->  Apps Script Web App (doPost)  <--HTTPS--  AI Server: Python Agent
                                                                       SQLite + Claude / Codex
```

- Agent chủ động gọi Web App; AI Server không mở port inbound.
- Không dùng Google Cloud Project, Service Account, Google Sheets API.
- SQLite là nguồn dữ liệu chính; Sheet chỉ là giao diện.
- Claude chạy headless stream-json; Codex qua app-server. Không dùng ConPTY.

## 3. Giao diện trang tính

Chỉ một sheet hiển thị, chia 3 vùng. Không checkbox hay nút; dropdown chỉ dùng cho 2 ô chọn dự án và session. Mọi điều khiển khác là lệnh gõ vào **ô nhập** rồi Enter; không bắt đầu bằng `/` là prompt gửi cho AI.

```text
   | TRÁI (A:D)              | GIỮA (F:J)                                  | PHẢI (M:Q)
 1 | Dự án   [ proj-a     ▼] | Session, dự án, loại, chế độ, giờ AI Server | TRA CỨU   | SESSION | LƯỢT CHẠY | DUYỆT | MẪU
 2 | Session [ 1 · api    ▼] | › [ ô nhập ............................. ]  | /help     | /new    | /stop     | /ok   | /review
 3 |                         | Đang chờ duyệt: <mã> <hành động>            | /projects | /open   | /end      | /no   |
 4 | # Tên Loại Tình trạng   | Nội dung | Trạng thái | Trả lời | ...       | /status   | /resume | /mode     |       |
 ------------------------------------------- cố định 4 dòng -------------------------------------------
 5+| 1 api claude chạy       | (lịch sử, mới nhất ở trên)                  | LỆNH MẪU (sửa được): Lệnh | Mô tả | Claude | Codex
```

- **4 dòng đầu cố định**: ô chọn, ô nhập, gợi ý duyệt, tiêu đề cột và lệnh hệ thống không trôi khi lịch sử dài.
- Vùng phải chia 5 cột theo nhóm (M–Q), dòng 1 là tên nhóm, dòng 2–4 là lệnh. Cột `MẪU` hiện tối đa 3 lệnh mẫu đầu tiên. Mô tả và tham số xem bằng `/help`. Cột hẹp để thấy đủ M–Q trên màn hình 1920px.
- Bảng lệnh mẫu người dùng sửa được nằm từ dòng 5.
- Gửi xong, lệnh chuyển xuống lịch sử với trạng thái "chờ" và ô nhập trống ngay (`onEdit`).
- Vùng trái đánh số session; đổi session ở vùng giữa bằng dropdown Session hoặc `/open <số>`. Session đang mở được đánh dấu `>`.
- **Dropdown Dự án:** danh sách dự án do AI Server gửi lên (chỉ `project_id`, tên; không gửi đường dẫn). Chọn dự án thì vùng trái và dropdown Session chỉ còn session của dự án đó, và mở session cập nhật gần nhất; chưa có session thì vùng giữa trống. Có mục "Tất cả".
- **Đổi session** (dropdown hoặc `/open`): xóa toàn bộ vùng lịch sử rồi dựng lại lịch sử, ghi chú, trạng thái chờ duyệt của session mới; 2 dropdown cập nhật theo. Xử lý tại Apps Script, không cần AI Server. Giống đổi hội thoại trong CLI: không sót dòng của session cũ.
- Giá trị dropdown chỉ để chọn hiển thị; quyền chạy vẫn do AI Server kiểm tra.
- Lịch sử và ghi chú của các session lưu ở một tab dữ liệu ẩn để đổi session được ngay.
- Trả lời dài được chia nhiều dòng, chỉ chèn ô trong vùng giữa để không xô lệch hai vùng bên.

### 3.1. Lệnh hệ thống (vùng phải dòng 1–4, chỉ đọc)

| Lệnh | Mô tả |
|---|---|
| `/help` | Giải thích chi tiết các lệnh |
| `/projects` | Liệt kê dự án được phép |
| `/new <dự án> <claude\|codex> [tên]` | Tạo session và mở luôn |
| `/open <số>` | Chuyển sang session khác |
| `/status` | Tình trạng session đang mở |
| `/stop` | Ngắt lượt đang chạy, giữ session |
| `/end` | Đóng session |
| `/resume` | Mở lại session đã đóng hoặc lỗi |
| `/mode <chế độ>` | Đổi chế độ quyền, không vượt mức tối đa ở AI Server |
| `/ok <mã>` | Đồng ý yêu cầu có mã ở dòng 3 |
| `/no <mã> [lý do]` | Từ chối yêu cầu có mã ở dòng 3 |
| `/clear` | Xóa ngữ cảnh AI, giữ session và lịch sử trên Sheet |
| `/compact` | Nén ngữ cảnh |
| `/context` | Xem mức dùng ngữ cảnh |
| `/model [tên]` | Xem hoặc đổi model |

- Lệnh áp dụng cho session đang mở.
- `/open`, `/status`, `/stop`, `/end`, `/ok`, `/no` được xử lý cả khi session đang chạy.
- Lệnh sai hoặc không tồn tại: báo lỗi ở "Trả lời", không gửi cho AI.

### 3.2. Lệnh mẫu (vùng phải, người dùng sửa được)

| Lệnh | Mô tả | Claude | Codex |
|---|---|---|---|
| `/review` | Review code | Review {noidung} | Review {noidung} |

- Gõ `/review file config`: Agent lấy cột theo loại của session, thay `{noidung}` bằng "file config".
- Không đặt trùng tên lệnh hệ thống.

### 3.3. Quy tắc chung

- Enter là gửi; muốn chạy lại thì gõ lệnh mới, giữ nguyên lịch sử.
- Khi chờ duyệt, dòng 3 hiện mã yêu cầu và ghi chú ở `F3` giữ chi tiết hành động. Vùng trái hiện "chờ duyệt".
- Agent không ghi đè cột "Ghi chú".

### 3.4. Xử lý lệnh và dữ liệu

| Xử lý ở đâu | Lệnh |
|---|---|
| Apps Script, ngay lập tức | `/help`, `/open`, chọn dropdown, lệnh sai |
| Agent trên AI Server, theo chu kỳ poll | Prompt, lệnh mẫu và các lệnh còn lại |

- Tab dữ liệu ẩn là nơi lưu hiển thị; vùng giữa chỉ là bản dựng của session đang mở. Output của session không mở vẫn được ghi vào tab ẩn.
- Mọi thao tác ghi dùng `LockService` và tìm dòng theo `row_id`, không theo số dòng.
- Vùng giữa chỉ hiện 9 lệnh gần nhất, kèm dòng báo số lệnh cũ hơn đã ẩn. Tab ẩn vẫn giữ 7 ngày.
- Tên dự án và tên session không chứa khoảng trắng.

## 4. Giao tiếp

| Action | Chức năng |
|---|---|
| sync | Gửi heartbeat, output, trạng thái, danh sách dự án; nhận dòng mới |
| claim | Nhận một dòng để chạy (dùng `LockService`) |

Polling theo trạng thái:

| Trạng thái | Chu kỳ |
|---|---|
| Đang chạy | 3–5 giây |
| Rảnh | 20–30 giây |
| Rảnh trên 10 phút | 60 giây |

## 5. Bảo mật

- Web App: Execute as "Me", access "Anyone"; mọi request phải có token ngẫu nhiên dài trong body.
- Token nằm trong Script Properties và `.env` AI Server; không đưa vào Git, log, URL, cell.
- Danh sách dự án và thư mục cho phép khai báo ở AI Server (authoritative).
- Text do Agent ghi phải được escape để không thành công thức.
- Không bỏ qua permission system của Claude Code / Codex.
- Trang tính không share cho người khác. Nếu dùng cho code của khách hàng thì phải đánh giá lại.

## 6. Ngoài phạm vi

Nhiều người dùng, nhiều host, sidebar, terminal ConPTY, HMAC/nonce, secret rotation tự động.

## 7. Definition of Done

Từ Client, chỉ dùng Google Sheet: tạo session, gửi prompt, thấy trả lời, nhập tiếp, ngắt, đóng, chạy nhiều session, duyệt hành động. Agent tự phục hồi sau mất mạng hoặc restart và không chạy lại prompt đã chạy.

## 8. Tương đương hành vi CLI

Mục tiêu: thao tác trên Sheet cho kết quả như ngồi trước CLI, trong giới hạn của một trang tính.

| Bắt buộc | Nội dung |
|---|---|
| Thấy việc AI đang làm | Lệnh đã chạy, file đã sửa hiện trong "Trả lời" (tóm tắt 1 dòng mỗi hành động) |
| Xin phép | Claude và Codex đều hỏi và chờ `/ok <mã>` hoặc `/no <mã>` (Claude qua `--permission-prompt-tool stdio`). Quá hạn thì tự từ chối |
| Lịch sử | Đổi session hoặc resume thấy lại đúng hội thoại |
| Ngắt | `/stop` tương đương Esc, session dùng tiếp được |

Chấp nhận khác CLI: trả lời hiện theo từng khối sau mỗi chu kỳ poll (không chạy từng chữ); lịch sử mới nhất ở trên; không có phím tắt, tự hoàn thành lệnh, hội thoại tạo trực tiếp trên CLI AI Server.
