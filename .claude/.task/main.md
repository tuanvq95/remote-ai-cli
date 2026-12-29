# REMOTE AI CONTROLLER

**Version:** 3.0 (bản cá nhân, giao diện trang tính)
**Bản trước:** [main.v2.md](main.v2.md)

## 1. Mục tiêu

Một người dùng điều khiển Claude Code và Codex trên máy A (Windows) từ máy B, chỉ bằng một Google Sheet cá nhân.

- Máy B chỉ cần trình duyệt.
- Giao diện nhìn như một trang tính bình thường: không sidebar, không menu riêng, không nút bấm, không màu mè.
- Toàn bộ thao tác là gõ vào ô rồi Enter.

## 2. Kiến trúc

```text
Máy B: Google Sheet  <-->  Apps Script Web App (doPost)  <--HTTPS--  Máy A: Python Agent
                                                                      SQLite + Claude / Codex
```

- Agent chủ động gọi Web App; máy A không mở port inbound.
- Không dùng Google Cloud Project, Service Account, Google Sheets API.
- SQLite là nguồn dữ liệu chính; Sheet chỉ là giao diện.
- Claude chạy headless stream-json; Codex qua app-server. Không dùng ConPTY.

## 3. Giao diện trang tính

Chỉ một sheet hiển thị, chia 3 vùng. Không dropdown, checkbox hay nút. Mọi điều khiển là lệnh gõ vào **ô nhập** rồi Enter; không bắt đầu bằng `/` là prompt gửi cho AI.

```text
| SESSION (trái)      | VÙNG LÀM VIỆC (giữa)                            | GHI CHÚ LỆNH (phải) |
| # Tên Loại Tình trạng | Session, dự án, loại, chế độ, giờ máy A        | Lệnh | Mô tả        |
| 1 api claude chạy   | Ô nhập: [..................................]    | /help ...           |
| 2 web codex  rảnh   | Nội dung | Trạng thái | Trả lời | Ghi chú | Giờ | Lệnh mẫu            |
|                     | (mới nhất ở trên)                               | Tên | Claude | Codex |
```

- Ô nhập cố định ở đầu vùng giữa, lịch sử mới nhất nằm ngay dưới, nên hai vùng bên luôn trong tầm nhìn.
- Gửi xong, lệnh chuyển xuống lịch sử với trạng thái "chờ" và ô nhập trống ngay (`onEdit`).
- Vùng trái đánh số session; `/open <số>` để đổi session ở vùng giữa. Session đang mở được đánh dấu `>`.
- Lịch sử và ghi chú của các session lưu ở một tab dữ liệu ẩn để đổi session được ngay.
- Trả lời dài được chia nhiều dòng, chỉ chèn ô trong vùng giữa để không xô lệch hai vùng bên.

### 3.1. Lệnh hệ thống (vùng phải, chỉ đọc)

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
| `/mode <chế độ>` | Đổi chế độ quyền, không vượt mức tối đa ở máy A |
| `/ok` | Đồng ý hành động đang chờ duyệt |
| `/no [lý do]` | Từ chối hành động đang chờ duyệt |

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
- Khi chờ duyệt, ô "Trả lời" nêu hành động đang xin phép; vùng trái hiện "chờ duyệt".
- Agent không ghi đè cột "Ghi chú".

### 3.4. Xử lý lệnh và dữ liệu

| Xử lý ở đâu | Lệnh |
|---|---|
| Apps Script, ngay lập tức | `/help`, `/open`, lệnh sai |
| Agent máy A, theo chu kỳ poll | Prompt, lệnh mẫu và các lệnh còn lại |

- Tab dữ liệu ẩn là nơi lưu hiển thị; vùng giữa chỉ là bản dựng của session đang mở. Output của session không mở vẫn được ghi vào tab ẩn.
- Mọi thao tác ghi dùng `LockService` và tìm dòng theo `row_id`, không theo số dòng.
- Vùng giữa chỉ hiện 50 lệnh gần nhất.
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
- Token nằm trong Script Properties và `.env` máy A; không đưa vào Git, log, URL, cell.
- Danh sách dự án và thư mục cho phép khai báo ở máy A (authoritative).
- Text do Agent ghi phải được escape để không thành công thức.
- Không bỏ qua permission system của Claude Code / Codex.
- Trang tính không share cho người khác. Nếu dùng cho code của khách hàng thì phải đánh giá lại.

## 6. Ngoài phạm vi

Nhiều người dùng, nhiều host, sidebar, terminal ConPTY, HMAC/nonce, secret rotation tự động.

## 7. Definition of Done

Từ máy B, chỉ dùng Google Sheet: tạo session, gửi prompt, thấy trả lời, nhập tiếp, ngắt, đóng, chạy nhiều session, duyệt hành động. Agent tự phục hồi sau mất mạng hoặc restart và không chạy lại prompt đã chạy.
