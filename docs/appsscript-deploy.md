# Deploy Apps Script (S2)

Chạy một lần trên Google Sheet của bạn. Code nằm trong [appsscript/](../appsscript/).

## 1. Tạo Spreadsheet + dán code

1. Tạo một Google Sheet riêng tư mới để kiểm thử. Sau khi nghiệm thu, có thể dùng lại các bước này cho Sheet cá nhân được chọn.
2. Mở **Extensions → Apps Script**.
3. Dùng **+ → Script** để tạo bảy file có tên tương ứng (`Config`, `DataStore`, `Commands`, `WebAppApi`, `OnEdit`, `Views`, `Setup`). Apps Script hiển thị đuôi `.gs`. Dán nội dung các file `.js` sau vào từng file tương ứng rồi lưu:
   - `Config.js`
   - `DataStore.js`
   - `Commands.js`
   - `WebAppApi.js`
   - `OnEdit.js`
   - `Views.js`
   - `Setup.js`
4. Nếu sao chép từ một project cũ, dùng project thử riêng để tránh trùng hàm `doPost`, `onEdit` và `setupRai`.

## 2. Chạy setup

1. Trong Apps Script editor, chọn hàm `setupRai` → **Run** → cấp quyền.
   (Không có menu riêng trên Sheet.)
2. Quay lại Sheet: chỉ có một sheet hiển thị `Điều khiển`, ô nhập ở `F2`.
   `_data` được ẩn. Chạy lại `setupRai` không xóa lịch sử và lệnh mẫu; sheet
   mặc định còn trống (`Sheet1`, …) bị xóa.
   Sau đó, mỗi lần agent máy A khởi động và kết nối được, bố cục tự được dựng/sửa
   lại (action `setup`). Bước tự động này không xóa sheet nào.
3. Mở **Project Settings → Script properties**. `setupRai` lưu `SPREADSHEET_ID` của Sheet vừa tạo và sinh `AGENT_TOKEN` khi chưa có. Đối chiếu ID với phần giữa `/d/` và `/edit` trong URL của Sheet. Sao chép giá trị `AGENT_TOKEN` vào `.env` máy A ở dòng `RAI_AGENT_TOKEN`.

Khi kiểm thử chuyển từ bản cũ, dùng bản sao có thể khôi phục trước khi chạy `setupRai`. Hành động này xóa các tab cũ mang tên `SESSION`, `Lệnh`, `Duyệt`.

### Nâng cấp bản đã deploy

1. Hoàn tất hoặc ngắt các lượt đang chạy. Dừng agent máy A. Nếu dùng Task Scheduler, chạy `scripts\stop-agent.ps1` và chỉ khởi động lại ở bước 5.
2. Thay nội dung **cả bảy file** `.js` trong Apps Script editor bằng mã của phiên bản mới, rồi lưu.
3. Chạy `setupRai` trong editor. Lịch sử, ghi chú và lệnh mẫu được giữ. Bố cục được dựng lại và bảng lệnh mẫu chuyển lên dòng 5.
4. Chọn **Deploy → Manage deployments → Edit → New version → Deploy**.
5. Cập nhật agent máy A lên cùng phiên bản rồi khởi động. Nếu dùng `scripts\upgrade.ps1`, chạy ở bước này vì script tự khởi động agent. Kiểm tra heartbeat và thử một yêu cầu duyệt trên Sheet kiểm thử. Dòng 3 phải hiện mã yêu cầu để nhập `/ok <mã>` hoặc `/no <mã>` vào `F2`. Yêu cầu còn dở từ trước khi agent khởi động lại sẽ hết hiệu lực. Gửi lại prompt nếu cần tạo yêu cầu mới.

## 3. Deploy Web App

1. Apps Script → **Deploy → New deployment**.
2. Chọn loại **Web app**.
3. **Execute as:** Me. **Who has access:** Anyone.
4. Deploy rồi sao chép **Web app URL** kết thúc bằng `/exec` vào `.env` máy A ở dòng `RAI_WEBAPP_URL`. Khi cập nhật deployment hiện có, chọn **Manage deployments → Edit → New version → Deploy**. [Google Apps Script Web Apps](https://developers.google.com/apps-script/guides/web#deploy_a_script_as_a_web_app)

## 4. Kiểm tra token

Từ PowerShell trên máy A, chạy hai POST trên Sheet thử. Ca token sai phải trả `success=false` và `unauthorized`. Ca token đúng phải trả `success=true` và có `server_time`. Token đúng được nhập ở lời nhắc ẩn và chuyển trong body qua stdin. `--location` cho phép đọc JSON sau redirect của Content Service. [Google Content Service](https://developers.google.com/apps-script/guides/content#redirects)

```powershell
$raiUrl = Read-Host 'URL /exec của Sheet thử'
$raiPost = @('--fail', '--silent', '--show-error', '--location', '--max-time', '30',
    '--header', 'Content-Type: application/json', '--data-binary', '@-')
$raiRejectedRaw = '{"token":"invalid-test-token","action":"sync"}' | curl.exe @raiPost $raiUrl
if ($LASTEXITCODE -ne 0) { throw 'Không nhận được phản hồi HTTP cho ca token sai' }
$raiRejected = $raiRejectedRaw -join '' | ConvertFrom-Json -ErrorAction Stop
$raiRejected | Select-Object success,error
if ($raiRejected.success -ne $false -or $raiRejected.error -ne 'unauthorized') {
    throw 'Kết quả token sai khác kỳ vọng'
}

$raiCredential = [pscredential]::new('agent', (Read-Host 'AGENT_TOKEN của Sheet thử' -AsSecureString))
$raiBody = @{
    token = $raiCredential.GetNetworkCredential().Password
    action = 'sync'
} | ConvertTo-Json -Compress
$raiAcceptedRaw = $raiBody | curl.exe @raiPost $raiUrl
$raiExit = $LASTEXITCODE
Remove-Variable -Name raiBody,raiCredential
if ($raiExit -ne 0) { throw 'Không nhận được phản hồi HTTP cho ca token đúng' }
$raiAccepted = $raiAcceptedRaw -join '' | ConvertFrom-Json -ErrorAction Stop
$raiAccepted | Select-Object success,error,server_time
if ($raiAccepted.success -ne $true -or -not $raiAccepted.server_time) {
    throw 'Sync chưa thành công. Kiểm tra Project Settings và Apps Script Executions.'
}
```

Nếu trả `spreadsheet not configured`, chạy `setupRai` trong editor rồi kiểm tra Script Properties và phiên bản Web App. Nếu trả `server error`, xem lần thực thi `doPost` trong **Executions** để xác minh quyền mở Sheet và ID đã lưu.

## 5. Thử onEdit

1. Vào ô **F2**, gõ `/help` rồi Enter.
2. Dòng mới xuất hiện ngay ở vùng giữa, trạng thái `xong`, cột "Trả lời" liệt kê lệnh.
3. Gõ một prompt khi chưa có session → trạng thái `lỗi`, có hướng dẫn.
4. Khi agent máy A hiện heartbeat, gõ `/projects` để kiểm lệnh đi qua Web App và agent. Chọn một dự án trong danh sách, dùng `/new <dự-án> claude` hoặc `/new <dự-án> codex`, rồi gửi `Chỉ trả lời RAI_SMOKE_OK`. Xác nhận prompt về trạng thái `xong` và thấy câu trả lời cùng session. [Hướng dẫn sử dụng](user-guide.md#2-workflow)

## Ghi chú

- Token chỉ nằm trong Script Properties + `.env` máy A; không có trong sheet, URL hay git.
- Muốn đổi token: xóa property `AGENT_TOKEN` trong Script Properties, chạy lại
  `setupRai` từ editor, rồi cập nhật `.env`.
- Mọi thao tác ghi đi qua `LockService`; dòng định danh bằng `row_id`, không dùng số dòng.
