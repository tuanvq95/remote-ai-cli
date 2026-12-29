# Deploy Apps Script (S2)

Chạy một lần trên Google Sheet của bạn. Code nằm trong [appsscript/](../appsscript/).

## 1. Tạo Spreadsheet + dán code

1. Tạo Google Sheet mới (đặt tên gì cũng được).
2. Mở **Extensions → Apps Script**.
3. Xóa hết nội dung `Code.gs` cũ (nếu có), tạo các file mới dán lần lượt nội dung từ repo:
   - `Config.js`
   - `DataStore.js`
   - `Commands.js`
   - `WebAppApi.js`
   - `OnEdit.js`
   - `Views.js`
   - `Setup.js`
4. Xóa `Sidebar.html` nếu còn (không dùng nữa).

## 2. Chạy setup

1. Trong Apps Script editor, chọn hàm `setupRai` → **Run** → cấp quyền.
   (Không có menu riêng trên Sheet.)
2. Quay lại Sheet: chỉ có một sheet hiển thị `Điều khiển`, ô nhập ở `F2`.
   `_data` được ẩn. Chạy lại `setupRai` không xóa lịch sử và lệnh mẫu; sheet
   mặc định còn trống (`Sheet1`, …) bị xóa.
   Sau đó, mỗi lần agent máy A khởi động và kết nối được, bố cục tự được dựng/sửa
   lại (action `setup`). Bước tự động này không xóa sheet nào.
3. Lấy token: **Project Settings → Script properties → `AGENT_TOKEN`**, copy vào
   `.env` máy A (`RAI_AGENT_TOKEN`). Token không được ghi vào log.

Đã từng dán bản cũ: thay toàn bộ file, chạy lại `setupRai` (các sheet `SESSION`,
`Lệnh`, `Duyệt` cũ sẽ bị xóa), rồi **Deploy → Manage deployments → New version**.

## 3. Deploy Web App

1. Apps Script → **Deploy → New deployment**.
2. Chọn loại **Web app**.
3. **Execute as:** Me. **Who has access:** Anyone.
4. Deploy → copy **Web app URL**.

## 4. Kiểm tra token

```powershell
curl -X POST "<WEB_APP_URL>" -H "Content-Type: application/json" `
  -d '{\"token\":\"sai\",\"action\":\"sync\"}'
# Kỳ vọng: {"success": false, "error": "unauthorized"}
```

Request đúng token (thay `<TOKEN>` và `<URL>`):

```powershell
curl -X POST "<URL>" -H "Content-Type: application/json" `
  -d '{\"token\":\"<TOKEN>\",\"action\":\"sync\",\"host_id\":\"host-a1\",\"heartbeat\":true}'
# Kỳ vọng: {"success": true, "commands": [], ...}
```

> Apps Script redirect 302 khi POST — curl tự follow; nếu không follow được thì
> thêm `-L`.

## 5. Thử onEdit

1. Vào ô **F2**, gõ `/help` rồi Enter.
2. Dòng mới xuất hiện ngay ở vùng giữa, trạng thái `xong`, cột "Trả lời" liệt kê lệnh.
3. Gõ một prompt khi chưa có session → trạng thái `lỗi`, có hướng dẫn.

## Ghi chú

- Token chỉ nằm trong Script Properties + `.env` máy A; không có trong sheet, URL hay git.
- Muốn đổi token: xóa property `AGENT_TOKEN` trong Script Properties, chạy lại
  `setupRai` từ editor, rồi cập nhật `.env`.
- Mọi thao tác ghi đi qua `LockService`; dòng định danh bằng `row_id`, không dùng số dòng.
