# User Guide — điều khiển từ Google Sheet

Một người dùng, một trang tính. Mọi thao tác là gõ vào ô rồi Enter —
không sidebar, không nút bấm.

## 1. Bố cục trang tính

Một sheet `Điều khiển`, 3 vùng, 4 dòng đầu cố định:

| Vùng | Nội dung |
|---|---|
| Trái (`A:D`) | **Dự án** (`B1`) và **Session** (`B2`) là dropdown; bên dưới là danh sách session (`>` là session đang mở) |
| Giữa (`F:J`) | Thông tin session, **ô nhập `F2`**, yêu cầu đang chờ duyệt (dòng 3), lịch sử 9 lệnh gần nhất (mới nhất ở trên) |
| Phải (`M:Q`) | Dòng 1–4: lệnh hệ thống theo nhóm và tên 3 lệnh mẫu đầu. Từ dòng 5: bảng lệnh mẫu của bạn |

Chọn **Dự án** thì chỉ còn session của dự án đó và mở session dùng gần nhất.
Danh sách dự án do AI Server gửi lên khi agent khởi động. Chọn **Session** (hoặc
`/open <số>`) thì vùng giữa được xóa và nạp lịch sử của session đó.

Lỡ sửa hỏng bố cục: khởi động lại agent ở AI Server, bố cục được dựng lại (lịch sử
và lệnh mẫu giữ nguyên).

Cột "Ghi chú" là của bạn: Agent không ghi đè. Trả lời dài được chia nhiều dòng.

## 2. Workflow

1. **Tạo session:** gõ `/new <dự án> claude` (hoặc `codex`) → Enter.
   Session mới xuất hiện ở vùng trái.
2. **Gửi prompt:** gõ bình thường (không bắt đầu bằng `/`) → Enter.
   AI trả lời ở vùng giữa.
3. **Đổi session:** chọn ở `B2`, hoặc gõ `/open <số>` với số ở cột `#` vùng trái.
4. **Ngắt / đóng:** `/stop` (ngắt lượt, giữ session) · `/end` (đóng).
5. **Mở lại sau restart:** `/resume`.
6. **Duyệt hành động:** đọc chi tiết trong ghi chú của ô `F3`. Nhập `/ok <mã>`
   để đồng ý hoặc `/no <mã>` để từ chối trong `F2`, với mã ghi ở dòng 3.
   Khi có nhiều yêu cầu, dòng 3 hiện yêu cầu cũ nhất. Nếu mã đã hết hiệu lực,
   Sheet báo lỗi để bạn xem lại yêu cầu hiện tại. Quá hạn thì agent tự từ chối
   (mặc định Claude 600 giây, Codex 300 giây).
7. **Theo dõi:** cột "Trả lời" ghi `▸` cho mỗi lệnh chạy, file đọc/sửa;
   `✗` là hành động không thành công (Claude).

## 3. Lệnh hệ thống

| Lệnh | Mô tả |
|---|---|
| `/help` | Liệt kê lệnh và mô tả |
| `/projects` | Liệt kê dự án được phép |
| `/new <dự án> <claude\|codex> [tên]` | Tạo session và mở luôn |
| `/open <số>` | Chuyển sang session khác |
| `/status` | Tình trạng session đang mở |
| `/stop` | Ngắt lượt đang chạy, giữ session |
| `/end` | Đóng session, giữ lịch sử |
| `/delete` | Xóa hẳn session đang mở và lịch sử của nó trên Sheet, app và AI Server. Không hỏi lại. File hội thoại do Claude/Codex tự lưu trên AI Server vẫn còn |
| `/resume` | Mở lại session đã đóng hoặc lỗi |
| `/mode <chế độ>` | Claude: `plan`, `dontAsk`, `default`, `acceptEdits`. Codex: `read-only`, `workspace-write`. Không vượt mức cấu hình ở AI Server |
| `/ok <mã>` | Đồng ý yêu cầu có mã ở dòng 3 |
| `/no <mã> [lý do]` | Từ chối yêu cầu có mã ở dòng 3 |
| `/clear` | Xóa ngữ cảnh AI, giữ session và lịch sử trên Sheet |
| `/compact` | Nén ngữ cảnh |
| `/context` | Xem mức dùng ngữ cảnh |
| `/model [tên]` | Xem hoặc đổi model |

Lệnh lạ (`/...` không có trong bảng) báo lỗi, không gửi cho AI.

## 4. Lệnh mẫu của bạn

Thêm dòng vào bảng lệnh mẫu (vùng phải, từ dòng 5): `Tên | Mô tả | Nội dung cho Claude | Nội dung cho Codex`.
Gõ `/review file config` → Sheet lấy cột theo loại của session đang mở,
thay `{noidung}` bằng phần còn lại rồi gửi cho AI.

## 5. Trạng thái

| Lệnh | Ý nghĩa |
|---|---|
| `chờ` | Agent chưa nhận (chu kỳ poll 4–60s tùy bận/rảnh) |
| `đang chạy` | AI đang xử lý, hoặc đang chờ bạn trả lời yêu cầu ở dòng 3 |
| `xong` / `lỗi` | Kết quả hoặc lý do lỗi nằm ở cột "Trả lời" |

Session: `đang tạo` · `rảnh` · `chạy` · `chờ duyệt` · `lỗi` (dùng `/resume`) · `đóng`.

`/help`, `/open` và lệnh sai được Sheet xử lý ngay, không cần AI Server.
