# User Guide — điều khiển từ Google Sheet

Một người dùng, một trang tính. Mọi thao tác là gõ vào ô rồi Enter —
không sidebar, không nút bấm.

## 1. Bố cục trang tính

Một sheet `Điều khiển`, 3 vùng:

| Vùng | Nội dung |
|---|---|
| Trái (`A:D`) | Session: số thứ tự (`>` là session đang mở), tên, loại, tình trạng |
| Giữa (`F:J`) | Dòng thông tin session, **ô nhập `F2`**, lịch sử của session đang mở (mới nhất ở trên, tối đa 50 lệnh) |
| Phải (`M:P`) | Bảng tra lệnh hệ thống và lệnh mẫu của bạn |

Lỡ sửa hỏng bố cục: khởi động lại agent ở máy A, bố cục được dựng lại (lịch sử
và lệnh mẫu giữ nguyên).

Cột "Ghi chú" là của bạn: Agent không ghi đè. Trả lời dài được chia nhiều dòng.

## 2. Workflow

1. **Tạo session:** gõ `/new <dự án> claude` (hoặc `codex`) → Enter.
   Session mới xuất hiện ở vùng trái.
2. **Gửi prompt:** gõ bình thường (không bắt đầu bằng `/`) → Enter.
   AI trả lời ở vùng giữa.
3. **Đổi session:** gõ `/open <số>` với số ở cột `#` vùng trái.
4. **Ngắt / đóng:** `/stop` (ngắt lượt, giữ session) · `/end` (đóng).
5. **Mở lại sau restart:** `/resume`.
6. **Duyệt hành động:** khi AI xin phép, gõ `/ok` (đồng ý) hoặc
   `/no <lý do>` (từ chối).

## 3. Lệnh hệ thống

| Lệnh | Mô tả |
|---|---|
| `/help` | Liệt kê lệnh và mô tả |
| `/projects` | Liệt kê dự án được phép |
| `/new <dự án> <claude\|codex> [tên]` | Tạo session và mở luôn |
| `/open <số>` | Chuyển sang session khác |
| `/status` | Tình trạng session đang mở |
| `/stop` | Ngắt lượt đang chạy, giữ session |
| `/end` | Đóng session |
| `/resume` | Mở lại session đã đóng hoặc lỗi |
| `/mode <chế độ>` | Claude: `plan`, `dontAsk`, `default`, `acceptEdits`. Codex: `read-only`, `workspace-write`. Không vượt mức cấu hình ở máy A |
| `/ok` | Đồng ý hành động đang chờ duyệt |
| `/no [lý do]` | Từ chối hành động đang chờ duyệt |

Lệnh lạ (`/...` không có trong bảng) báo lỗi, không gửi cho AI.

## 4. Lệnh mẫu của bạn

Thêm dòng vào vùng phải: `Tên | Mô tả | Nội dung cho Claude | Nội dung cho Codex`.
Gõ `/review file config` → Sheet lấy cột theo loại của session đang mở,
thay `{noidung}` bằng phần còn lại rồi gửi cho AI.

## 5. Trạng thái

| Lệnh | Ý nghĩa |
|---|---|
| `chờ` | Agent chưa nhận (chu kỳ poll 4–60s tùy bận/rảnh) |
| `đang chạy` | AI đang xử lý, hoặc đang chờ bạn `/ok` `/no` |
| `xong` / `lỗi` | Kết quả hoặc lý do lỗi nằm ở cột "Trả lời" |

Session: `đang tạo` · `rảnh` · `chạy` · `chờ duyệt` · `lỗi` (dùng `/resume`) · `đóng`.

`/help`, `/open` và lệnh sai được Sheet xử lý ngay, không cần máy A.
