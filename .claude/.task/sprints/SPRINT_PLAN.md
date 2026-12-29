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

## S1 – Sửa lỗi lõi

- [ ] S1-1 Tách interface transport khỏi `AgentCore`
- [ ] S1-2 Dự án và thư mục cho phép đọc từ config máy A; bắt buộc có (B1)
- [ ] S1-3 So sánh đường dẫn theo thư mục; bỏ override `cwd` (B6)
- [ ] S1-4 Vòng lặp không bị chặn khi chờ duyệt (B4)
- [ ] S1-5 Chỉ một đường ghi output (B7)
- [ ] S1-6 Resume Claude từ `provider_session_id`; đóng được session lỗi (B8, B9)
- [ ] S1-7 Lock SQLite khi nhiều thread (B10)

**Exit:** mỗi lỗi có test fail trước, pass sau.

## S2 – Trang tính và Web App

- [ ] S2-1 `doPost` với `sync`, `claim`; kiểm tra token
- [ ] S2-2 Hàm setup dựng sheet 3 vùng và tab dữ liệu ẩn
- [ ] S2-3 `onEdit`: chuyển lệnh từ ô nhập vào lịch sử, `row_id`, lock
- [ ] S2-4 `/open`, `/help`, báo lỗi lệnh sai; danh sách session bên trái
- [ ] S2-5 Vùng phải: mô tả lệnh và bảng lệnh mẫu
- [ ] S2-6 Escape công thức; chia trả lời dài trong vùng giữa; giữ cột "Ghi chú"
- [ ] S2-7 Xóa `Sidebar.html` và menu cũ

**Exit:** trên Sheet thật, gõ lệnh và đổi session được; request sai token bị từ chối.

## S3 – Nối Agent với Claude

- [ ] S3-1 `apps_script_client.py`: follow redirect, timeout, backoff, không chồng request
- [ ] S3-2 Đồng bộ lệnh, output, trạng thái, dự án; chống trùng khi retry
- [ ] S3-3 Polling theo trạng thái (3–5 / 20–30 / 60 giây)
- [ ] S3-4 Prompt, lệnh mẫu, `/new`, `/projects`
- [ ] S3-5 `/status`, `/stop`, `/end`, `/resume`, `/mode`
- [ ] S3-6 Chế độ quyền mặc định an toàn, có mức tối đa ở máy A
- [ ] S3-7 Xóa code Sheets API và dependency `google-*`; viết lại hướng dẫn cài đặt

**Exit:** từ máy B, chỉ dùng Sheet, điều khiển được Claude trên máy A thật.

## S4 – Codex và duyệt lệnh

- [ ] S4-1 Codex: gửi, ngắt, đóng, resume
- [ ] S4-2 `/ok`, `/no` cho Codex (B5)
- [ ] S4-3 `/ok`, `/no` cho Claude (theo kết quả S0-4)
- [ ] S4-4 Nhiều session chạy đồng thời không lẫn output

**Exit:** chạy thật cả hai, gồm một lượt đồng ý và một lượt từ chối.

## S5 – Ổn định và triển khai

- [ ] S5-1 Test mất mạng, restart, reboot
- [ ] S5-2 Lệnh chưa rõ kết quả thì không tự chạy lại
- [ ] S5-3 Task Scheduler, log rotation, backup trên máy A
- [ ] S5-4 Dọn lịch sử cũ; đo quota khi chạy 24h
- [ ] S5-5 Hướng dẫn sử dụng và xử lý sự cố

**Exit:** đạt Definition of Done trong main.md §7.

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
