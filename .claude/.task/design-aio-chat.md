# Thiết kế: Tab Claude trong All-in-One Messenger

**Ngày:** 2027-01-01 · **Trạng thái:** đã duyệt 2027-01-01 · **Repo:** `remote-ai-cli` (máy A, Apps Script) và `All_Messenger` (máy B)
**Thay thế:** giao diện trang tính ở [main.md](main.md) §3. Các phần khác của main.md giữ nguyên.

## 1. Vì sao làm

Gõ lệnh vào ô Google Sheet bất tiện và phải mở thêm một trang ngoài All-in-One, app vốn đã mở cả ngày ở máy B. Tab Claude cho phép điều khiển Claude Code và Codex trên máy A như đang dùng một trang chat bình thường. Google Sheet chỉ còn là nơi trung chuyển và lưu dữ liệu.

**Thành công khi:** từ All-in-One, không mở Google Sheet lần nào, người dùng tạo được cuộc chat, gửi lệnh, đọc trả lời, duyệt hoặc từ chối hành động, dừng lượt chạy và quay lại cuộc chat cũ.

## 2. Phạm vi

| Người dùng đã chốt | |
|---|---|
| Điều khiển | Chỉ từ All-in-One. Bỏ giao diện ô trên Google Sheet |
| Giao diện | Bố cục kiểu Claude web, có sáng/tối, nhìn qua như trang chat bình thường |
| Ẩn/hiện | Có tuỳ chọn trong Cài đặt, mặc định ẩn |
| Tên và biểu tượng | Ban đầu là "Claude" và logo Claude; sửa được cả hai trong Cài đặt |
| Thông báo | Bật/tắt theo từng web trong Cài đặt, mặc định tắt. Chỉ web đã bật mới được chèn script thông báo |
| Nội dung gửi | Chỉ chữ |
| Tốc độ | Giữ như hiện tại. Giảm số request thừa, không tăng |

**Không làm ở bản này:** gửi ảnh/file, điều khiển từ điện thoại, nhiều người dùng, nhiều máy A, chữ hiện dần từng ký tự, tăng tốc nhận lệnh.

**Coi là thất bại dù chạy được:** gửi trùng làm AI chạy một lệnh hai lần; duyệt nhầm hành động; mất lệnh mẫu hoặc lịch sử khi nâng cấp; request chạy liên tục khi không có việc; lộ mã bí mật.

**Giới hạn cần biết:** "không bị để ý" chỉ áp dụng cho người nhìn vào màn hình. Kết nối tới Google vẫn thấy được trên mạng, và nội dung chat nằm trên Google Sheet.

## 3. Các cách đã cân nhắc

| Cách | Được | Mất | Kết quả |
|---|---|---|---|
| Giữ kết nối chờ sẵn | Nhận lệnh sau khoảng 1–3 giây (ước tính) | Web App chạy gần như liên tục | Không chọn |
| Hỏi nhanh hơn (3 giây) | Sửa ít | Nhiều request hơn | Không chọn |
| **Giữ chu kỳ cũ, chỉ hỏi khi có việc** | Ít request nhất, ít rủi ro | Lệnh đầu sau lúc nghỉ vẫn chờ tới 60 giây | **Người dùng chọn** |

Nơi đặt giao diện: trang HTML đóng gói trong All-in-One, chạy trong WebView2. Không đặt trên Google, vì sẽ phải đăng nhập Google và mã bí mật nằm trong trang. Không viết bằng XAML, vì phải tự làm phần hiển thị Markdown và code.

## 4. Kiến trúc

```text
Máy B: All-in-One Messenger                     Google                         Máy A
┌──────────────────────────────┐        ┌────────────────────┐        ┌──────────────────┐
│ Trang chat (HTML trong app)  │        │ Apps Script Web App│        │ Python Agent     │
│        ↕ tin nhắn nội bộ     │ HTTPS  │  submit, view  ←B  │ HTTPS  │ SQLite           │
│ RemoteAiClient (C#)          │ ─────► │  sync, claim   ←A  │ ◄───── │ Claude / Codex   │
│  giữ mã, gửi, hỏi, thông báo │        │ Google Sheet _data │        │                  │
└──────────────────────────────┘        └────────────────────┘        └──────────────────┘
```

- Trang chat không tự gọi mạng và không biết mã bí mật. Mọi request đi qua `RemoteAiClient`.
- `RemoteAiClient` chạy độc lập với trang chat. Đóng trang để tiết kiệm RAM thì vẫn nhận thông báo.
- SQLite ở máy A vẫn là dữ liệu gốc. Máy A vẫn là nơi duy nhất quyết định dự án và quyền được phép.

## 5. Giao diện

```text
┌──┬─────────────────┬──────────────────────────────────────────┐
│Ms│ + Cuộc chat mới │ Sửa lỗi login · proj-a · Claude  ● online│
│Za│ Dự án: Tất cả ▾ │                                          │
│Te│ ● Sửa lỗi login │        Bạn: sửa lỗi đăng nhập giúp tôi   │
│Cl│   Viết test API │  ▸ Đọc src/auth.py                       │
│  │   Codex: docs   │  Lỗi nằm ở hàm check_token...            │
│  │                 │  ┌ Xin chạy: pytest tests ─────────────┐ │
│  │                 │  │            [Đồng ý]  [Từ chối]      │ │
│⚙ │                 │  └─────────────────────────────────────┘ │
│  │                 │ [ Nhắn tin...   Model ▾  Chế độ ▾  ■ Dừng ]│
└──┴─────────────────┴──────────────────────────────────────────┘
```

- **Cuộc chat mới:** chọn dự án và Claude/Codex, gõ tin đầu tiên. App tạo session và gửi luôn tin đó. Tên mặc định là đoạn đầu của tin.
- **Hội thoại:** tin cũ ở trên, mới ở dưới. Hiển thị Markdown, khối code có nút sao chép. Dòng `▸` (lệnh đã chạy, file đã sửa) hiện nhỏ và nhạt hơn.
- **Ô nhập:** Enter để gửi, Shift+Enter để xuống dòng. Đang gõ dở mà đóng tab thì mở lại vẫn còn.
- **Lệnh `/`:** gõ `/` hiện danh sách lệnh hệ thống và lệnh mẫu. Mọi lệnh cũ vẫn dùng được; `/open` được thay bằng bấm vào danh sách.
- **Duyệt:** nút gắn với đúng yêu cầu đang hiện. Yêu cầu hết hạn thì nút tắt và ghi rõ lý do.
- **Trạng thái tin:** đang gửi, chờ máy A, đang chạy, xong, lỗi. Gửi lỗi thì giữ lại nội dung và có nút gửi lại.
- **Máy A online/offline:** dựa trên lần liên lạc gần nhất. Offline vẫn gửi được, kèm cảnh báo lệnh chờ quá 5 phút sẽ bị từ chối.
- **Sáng/tối:** theo nút có sẵn của app. Tên và logo của tab lấy từ Cài đặt, ban đầu là "Claude" và logo Claude; cuộc chat Codex vẫn ghi rõ "Codex" trong danh sách.

## 6. Giao tiếp

### Hành động mới của Web App (dùng mã của máy B)

| Hành động | Gửi lên | Trả về |
|---|---|---|
| `submit` | `command_id` do app sinh, `session_id` hoặc `new_session`, `text`, `approval_id` nếu duyệt | Trạng thái nhận lệnh |
| `view` | `session_id`, `since` (mốc lần trước) | `{unchanged}` hoặc các dòng thay đổi, danh sách session và dự án, lần cuối máy A liên lạc |

- Gửi lại cùng `command_id` không tạo lệnh thứ hai.
- `submit` luôn kèm `session_id`, không phụ thuộc "session đang mở" lưu chung.
- Không có gì mới thì `view` trả lời mà không đọc bảng dữ liệu.
- Mã máy B (`CLIENT_TOKEN`) chỉ gọi được `submit`, `view`. Mã máy A (`AGENT_TOKEN`) chỉ gọi được `sync`, `claim`, `setup`. Đổi được từng mã riêng.

### Khi nào gửi request

| Tình huống | Máy B |
|---|---|
| Mở tab, đổi cuộc chat, quay lại cửa sổ app, bấm làm mới | 1 lần |
| Có lệnh đang chờ hoặc đang chạy, đang xem tab | Mỗi 4 giây; sau 2 phút không có gì mới thì 10 giây |
| Có lệnh đang chờ hoặc đang chạy, không xem tab, thông báo bật | Mỗi 15 giây |
| Không xem tab, thông báo tắt | **Không gửi** |
| Không có việc gì đang chờ | **Không gửi** |
| Mất mạng hoặc lỗi | Thưa dần tới 60 giây |

Máy A giữ chu kỳ 4/25/60 giây. Tín hiệu "còn sống" hiện gửi riêng mỗi 30 giây sẽ được gộp vào request hỏi lệnh. Khi rảnh lâu, số request giảm từ khoảng 4.320 xuống 1.440 mỗi ngày (tính theo cấu hình mặc định).

## 7. Cài đặt, bảo mật, dữ liệu

- **Mặc định ẩn.** Khi bật, người dùng nhập link Web App và mã máy B, có nút "Kiểm tra kết nối".
- Nút sửa của dòng Claude mở hộp thoại có sẵn để đổi tên và logo. Không có nút xoá; có lựa chọn trả về tên và logo ban đầu.
- Mã được mã hoá theo tài khoản Windows (DPAPI), không ghi dạng chữ thường vào `settings.json`, không ghi log.
- Trả lời của AI là nội dung không tin cậy: lọc HTML trước khi hiển thị, trang chặn script ngoài, thư viện đóng gói sẵn. Link mở bằng trình duyệt ngoài.
- Thông báo của tab Claude (khi bật) chỉ ghi "<tên tab>: có phản hồi mới" hoặc "<tên tab>: cần bạn duyệt", không kèm nội dung.
- Lịch sử trên Sheet giữ 7 ngày như hiện tại.

### Thông báo theo từng web

Mỗi dòng trong danh sách web ở Cài đặt (Messenger, Zalo, Teams, tab Claude và web tự thêm) có một nút chuông, **mặc định tắt**.

| | Chuông tắt (mặc định) | Chuông bật |
|---|---|---|
| Script thông báo và đếm tin | Không chèn | Chèn |
| Thông báo Windows, số trên biểu tượng | Không | Có |
| Chạy nền | Chỉ tải khi mở, tự đóng sau 10 phút không dùng | Luôn chạy để nhận tin |
| Phím tắt Alt+số, Alt+F5 | Có | Có |

- Nút này **thay cho** nút chuông/trăng đang làm ở `feature/reduce-ram-startup`: tắt thông báo thì không cần chạy nền, nên một nút là đủ và mặc định tốn ít RAM nhất.
- Script hiện tại gộp cả thông báo lẫn phím tắt. Tách làm hai để tắt thông báo không làm mất phím tắt.
- Web từng được cấp quyền có thể tự hiện thông báo dù không có script, nên khi tắt phải chặn luôn ở WebView2.
- Đổi nút thì tab đó được tải lại để áp dụng ngay.
- Sau khi cập nhật, mọi web đều ở trạng thái tắt, kể cả Messenger, Zalo, Teams đang có thông báo. Lần mở đầu tiên app hiện một dòng nhắc trong Cài đặt.

### Gỡ giao diện ô

- Làm **sau cùng**, khi tab mới đã chạy ổn, để lúc nào cũng có một cách điều khiển.
- Bảng lệnh mẫu chuyển sang một trang tính riêng tên "Lệnh mẫu", vẫn sửa bằng tay ở đó.
- Trang "Điều khiển" được đổi tên và ẩn đi, không xoá. Ghi chú cũ vẫn nằm trong dữ liệu nhưng tab mới không hiển thị.

## 8. Chia sprint

| Sprint | Repo | Kết quả nhìn thấy được | Việc chính |
|---|---|---|---|
| **S9** Cổng cho máy B | remote-ai-cli | Gửi lệnh và đọc trả lời bằng request thử, trên Sheet thật | `submit`, `view`, mã riêng cho máy B, test, hướng dẫn deploy. Giao diện ô vẫn chạy |
| **S10** Cài đặt và nền của tab | All_Messenger | Bật/tắt thông báo từng web. Bật tab Claude, báo kết nối thành công | Thông báo theo từng web, cài đặt kết nối, mã hoá mã bí mật, `RemoteAiClient`, trang rỗng chạy trong tab |
| **S11** Chat | All_Messenger | **Bản dùng được đầu tiên:** tạo chat, gửi, đọc, đổi cuộc chat | Giao diện, sáng/tối, Markdown, trạng thái tin |
| **S12** Điều khiển đủ | All_Messenger | Làm được mọi việc mà không mở Sheet | Duyệt, dừng, model, chế độ, lệnh `/`, lệnh mẫu, thông báo |
| **S13** Gỡ giao diện ô | Cả hai | Sheet chỉ còn dữ liệu, ít request hơn | Chuyển lệnh mẫu, gộp tín hiệu, tài liệu, thử toàn bộ trên máy thật |

Sprint chỉ đóng khi đã chạy thật, không chỉ pass test. S10 có thể làm song song với S9 bằng Web App giả lập.

**Rủi ro chính:** Sprint Plan cũ ghi S7–S8 chưa thử trên Google Sheet thật, nên S9 bắt đầu bằng việc xác nhận bản hiện tại chạy thật. Codex mới được kiểm bằng giả lập do mạng máy thử bị chặn.

## 9. Nhánh

| Repo | Nhánh | Tách từ |
|---|---|---|
| remote-ai-cli | `feat/s9-aio-chat-tab` | `feat/s8-2-claude-approvals` (hơn `dev` 12 commit, có phần duyệt lệnh cần dùng) |
| All_Messenger | `feature/claude-tab` | `feature/reduce-ram-startup` (cần cơ chế đóng/mở tab theo nhu cầu), sau khi nhánh này được commit |

## 10. Người viết tự quyết

Mã riêng cho máy B; thông báo không kèm nội dung; lệnh mẫu sửa trên một trang tính riêng; bỏ hiển thị ghi chú; các chu kỳ 4/10/15 giây; giữ lịch sử 7 ngày.

Để lại cho bước lập kế hoạch: thư viện Markdown, cấu trúc file trang chat, cách đánh số mốc thay đổi, cách viết test C#.
