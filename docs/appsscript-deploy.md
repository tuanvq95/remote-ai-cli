# Deploy Apps Script (S2)

Chạy một lần trên Google Sheet của bạn. Code nằm trong [appsscript/](../appsscript/).

## 1. Tạo Spreadsheet + dán code

1. Tạo một Google Sheet riêng tư mới để kiểm thử. Sau khi nghiệm thu, có thể dùng lại các bước này cho Sheet cá nhân được chọn.
2. Mở **Extensions → Apps Script**.
3. Dùng **+ → Script** để tạo tám file có tên tương ứng (`Config`, `DataStore`, `Commands`, `WebAppApi`, `ClientApi`, `OnEdit`, `Views`, `Setup`). Apps Script hiển thị đuôi `.gs`. Dán nội dung các file `.js` sau vào từng file tương ứng rồi lưu:
   - `Config.js`
   - `DataStore.js`
   - `Commands.js`
   - `WebAppApi.js`
   - `ClientApi.js`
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
   Sau đó, mỗi lần agent trên AI Server khởi động và kết nối được, bố cục tự được dựng/sửa
   lại (action `setup`). Bước tự động này không xóa sheet nào.
3. Mở **Project Settings → Script properties**. `setupRai` lưu `SPREADSHEET_ID` của Sheet vừa tạo và sinh `AGENT_TOKEN` khi chưa có. Đối chiếu ID với phần giữa `/d/` và `/edit` trong URL của Sheet. Giữ lại giá trị `AGENT_TOKEN` để dán khi chạy `setup.cmd` trên AI Server.
4. `setupRai` cũng sinh `CLIENT_TOKEN` cho tab Claude trong All-in-One Messenger. Mã này chỉ gửi lệnh và đọc hội thoại được (`submit`, `view`); `AGENT_TOKEN` chỉ dùng cho AI Server (`sync`, `claim`, `setup`). Đừng dùng lẫn hai mã.

Khi kiểm thử chuyển từ bản cũ, dùng bản sao có thể khôi phục trước khi chạy `setupRai`. Hành động này xóa các tab cũ mang tên `SESSION`, `Lệnh`, `Duyệt`.

### Nâng cấp bản đã deploy

1. Sao lưu Sheet: **File → Make a copy**. Hoàn tất hoặc ngắt các lượt đang chạy, rồi tắt agent bằng nút **Tắt** trong `manager.cmd` hoặc `scripts\stop-agent.ps1`. Chỉ bật lại ở bước 5.
2. Thay nội dung **cả tám file** `.js` trong Apps Script editor rồi lưu. Bản cũ chưa có `ClientApi`, tạo thêm bằng **+ → Script**.
3. Chạy `setupRai` trong editor. Lịch sử, ghi chú và lệnh mẫu được giữ; bố cục được dựng lại (lệnh mẫu chuyển lên dòng 5). `CLIENT_TOKEN` được sinh nếu chưa có, `AGENT_TOKEN` giữ nguyên.
4. **Deploy → Manage deployments → Edit → New version → Deploy**.
5. Cập nhật mã trên AI Server lên cùng phiên bản rồi bật agent. `scripts\upgrade.ps1` tự bật agent nên chạy ở bước này. Thử một yêu cầu duyệt: dòng 3 phải hiện mã để nhập `/ok <mã>` hoặc `/no <mã>` vào `F2`. Yêu cầu còn dở từ trước khi agent khởi động lại sẽ hết hiệu lực; gửi lại prompt nếu cần.

## 3. Deploy Web App

1. Apps Script → **Deploy → New deployment**.
2. Chọn loại **Web app**.
3. **Execute as:** Me. **Who has access:** Anyone.
4. Deploy rồi sao chép **Web app URL** kết thúc bằng `/exec` để dán khi chạy `setup.cmd` trên AI Server. Khi cập nhật deployment hiện có, chọn **Manage deployments → Edit → New version → Deploy**. [Google Apps Script Web Apps](https://developers.google.com/apps-script/guides/web#deploy_a_script_as_a_web_app)

## 4. Kiểm tra token

Từ PowerShell trên AI Server, chạy hai POST trên Sheet thử. Ca token sai phải trả `success=false` và `unauthorized`. Ca token đúng phải trả `success=true` và có `server_time`. Token đúng được nhập ở lời nhắc ẩn và chuyển trong body qua stdin. `--location` cho phép đọc JSON sau redirect của Content Service. [Google Content Service](https://developers.google.com/apps-script/guides/content#redirects)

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
4. Khi agent trên AI Server hiện heartbeat, gõ `/projects` để kiểm lệnh đi qua Web App và agent. Chọn một dự án trong danh sách, dùng `/new <dự-án> claude` hoặc `/new <dự-án> codex`, rồi gửi `Chỉ trả lời RAI_SMOKE_OK`. Xác nhận prompt về trạng thái `xong` và thấy câu trả lời cùng session. [Hướng dẫn sử dụng](user-guide.md#2-workflow)

## 6. Thử tab Claude của All-in-One

Chạy trước khi nhập mã vào All-in-One, trong lúc agent trên AI Server đang chạy:

```powershell
.\scripts\client-smoke.ps1 -Url https://script.google.com/macros/s/.../exec
```

Nếu Windows chặn script, chạy `powershell -ExecutionPolicy Bypass -File .\scripts\client-smoke.ps1 -Url ...`.

Script hỏi `CLIENT_TOKEN` ở lời nhắc ẩn và tên một dự án (thêm `-Provider codex` để thử Codex). Nó tạo cuộc chat `Thử kết nối`, gửi cùng một tin hai lần để kiểm chống trùng, chờ câu trả lời tối đa 3 phút, rồi đóng cuộc chat đó. Dòng cuối là `PASS`, hoặc `FAIL` kèm lý do:

| Lý do | Cách xử lý |
| --- | --- |
| `unauthorized` | Nhập nhầm mã (thường là `AGENT_TOKEN`), hoặc deployment còn chạy bản cũ: **Manage deployments → Edit → New version → Deploy** |
| `Web App không trả JSON` | Sai URL, hoặc **Who has access** chưa phải **Anyone** |
| `Quá 180 giây, lệnh vẫn là PENDING` | Agent trên AI Server chưa chạy |
| `Unknown project ...` hoặc `... not whitelisted` | Dự án không có trong `config.yaml` của AI Server |

Sau đó nhập URL và `CLIENT_TOKEN` trong phần cài đặt tab Claude của All-in-One.

## Ghi chú

- `AGENT_TOKEN` chỉ nằm trong Script Properties và `.env` AI Server. `CLIENT_TOKEN` chỉ nằm
  trong Script Properties và cài đặt All-in-One (đã mã hóa). Không mã nào có trong
  sheet, URL hay git.
- Muốn đổi mã: xóa property tương ứng trong Script Properties, chạy lại `setupRai` từ
  editor, rồi cập nhật `.env` (AI Server) hoặc cài đặt All-in-One.
- Mọi thao tác ghi đi qua `LockService`; dòng định danh bằng `row_id`, không dùng số dòng.
