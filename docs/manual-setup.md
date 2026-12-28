# Manual Setup (T2.1) — một lần, cần thao tác tay trên Google Cloud

> Việc này **không làm được bằng code** — cần đăng nhập Google account của bạn.
> Ước tính: 10–15 phút.

## 1. Tạo Google Cloud Project

1. Vào https://console.cloud.google.com/projectcreate
2. Tên project: `remote-ai-controller` (hoặc tùy ý) → Create

## 2. Enable Google Sheets API

1. Menu → APIs & Services → Library
2. Tìm "Google Sheets API" → Enable

## 3. Tạo Service Account

1. Menu → APIs & Services → Credentials → Create Credentials → Service Account
2. Tên: `rai-agent` → Create (bỏ qua các bước grant quyền IAM)
3. Mở service account vừa tạo → Keys → Add Key → Create new key → JSON
4. Tải file về, đặt vào máy A: `d:\_Project\GitClone\remote-ai-cli\credentials\service-account.json`
   (thư mục `credentials/` đã được gitignore)

## 4. Tạo Google Spreadsheet

1. Vào https://sheets.new
2. Đặt tên: `Remote AI Controller`
3. Copy spreadsheet ID từ URL:
   `https://docs.google.com/spreadsheets/d/<ID_HERE>/edit`
4. **Share** spreadsheet với email service account (dạng
   `rai-agent@<project>.iam.gserviceaccount.com`) với quyền **Editor**
   → bước này bắt buộc, nếu thiếu agent chỉ đọc được với lỗi 403

## 5. Cấu hình máy A

```powershell
cd d:\_Project\GitClone\remote-ai-cli
copy .env.example .env
# Sửa .env:
#   GOOGLE_APPLICATION_CREDENTIALS=d:/_Project/GitClone/remote-ai-cli/credentials/service-account.json
#   RAI_SPREADSHEET_ID=<ID từ bước 4>
```

## 6. Bootstrap sheet structure (máy B)

1. Mở spreadsheet → Extensions → Apps Script
2. Copy nội dung `appsscript/Code.gs` vào
3. Chạy function `bootstrapSheets` lần đầu (cần cấp quyền)
4. Sau này có menu "Remote AI → Bootstrap sheets"

## 7. Test Sprint 1

Trên máy A:

```powershell
.venv\Scripts\Activate.ps1
rai-agent
```

Kỳ vọng: log "Sheets health check" OK, HOSTS sheet có dòng host với status ONLINE.

Trên máy B (Apps Script editor → chạy `enqueueCommand('host-a1', 'PING', '{}', '')`):
kỳ vọng agent log nhận command PING và OUTPUT sheet có dòng `[echo] pong`.