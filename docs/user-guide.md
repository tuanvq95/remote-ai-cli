# User Guide (M14) — vận hành từ máy B (Google Sheets Sidebar)

Điều khiển AI agent trên máy A hoàn toàn từ trình duyệt — không cần SSH,
không cần mở máy A.

## 1. Mở Sidebar

1. Mở spreadsheet `Remote AI Controller`
2. Menu **Remote AI → Open Sidebar**
3. Lần đầu: chạy **Remote AI → Bootstrap sheets** để tạo cấu trúc sheet

## 2. Layout

| Khối | Chức năng |
|---|---|
| Header | Tên host + dot trạng thái (xanh = ONLINE,heartbeat < 90s) + nút ⟳ |
| New session | Chọn project (chỉ project whitelist) + provider (Claude/Codex) + title → Create |
| Sessions | Danh sách session với badge status; click để chọn |
| Control | Ô prompt (Ctrl+Enter gửi), Send / Interrupt / Terminate |
| ⏳ Approvals | Hiện khi có action chờ duyệt — Approve / Deny (M11) |
| Output | Stream output của session đang chọn, auto-scroll |
| Recent commands | 10 command gần nhất với status |

## 3. Workflow cơ bản

1. **Tạo session:** chọn project + provider → Create. Chờ badge thành IDLE
   (session list tự refresh 5s).
2. **Gửi prompt:** chọn session → gõ → Send (hoặc Ctrl+Enter). Nếu session
   đang RUNNING, prompt được queue — gửi sau khi turn hiện tại xong.
3. **Xem output:** click session → output stream về (poll 2.5s). Bỏ auto-scroll
   nếu muốn đọc lại từ đầu.
4. **Interrupt:** dừng turn đang chạy, process sống tiếp — gửi prompt mới được.
5. **Terminate:** đóng hoàn toàn session (có confirm).

## 4. Trạng thái session (badge)

| Badge | Nghĩa | Làm gì |
|---|---|---|
| CREATING | Đang khởi tạo provider process | Chờ |
| IDLE | Sẵn sàng | Gửi prompt |
| RUNNING | Turn đang chạy | Đợi / Interrupt / Queue prompt |
| PENDING_APPROVAL | Đang chờ duyệt hành động (M11) | Xem khối Approvals |
| ERROR | Lỗi (process chết, turn fail...) | Xem output, Terminate rồi tạo lại |
| CLOSED | Đã đóng | — |

## 5. Approval workflow (M11)

Hai loại approval, cùng một khối Approvals:

- **Command-level:** action được cấu hình nhạy cảm (ví dụ TERMINATE) khi gửi
  sẽ chờ. Approve → lệnh chạy; Deny → lệnh FAILED, không chạy gì (E2E-16).
- **Provider-level (Codex `on-request`):** giữa turn, Codex hỏi chạy command
  gì đó → hiện approval với nội dung command. Approve = cho chạy lần này;
  Deny = từ chối, Codex tiếp tục turn.

Timeout mặc định 600s — không duyệt thì tự TIMEOUT, hành động không xảy ra.
Mọi quyết định ghi audit (ai duyệt, lúc nào) trong APPROVALS sheet + log.

## 6. Mẹo

- Prompt giữa turn: cứ gửi — agent queue, không mất.
- Nhiều session song song: tạo bao nhiêu tùy `max_sessions` (mặc định 10);
  prompt không bao giờ nhầm session.
- Mất mạng máy A: Sidebar chuyển OFFLINE; khi agent sống lại, output cũ
  được flush bù (không mất lịch sử).
- Agent restart: session cũ thành ERROR (process đã mất) — với Codex có thể
  resume context qua `provider_session_id`; tạo session mới nếu cần.

## 7. Câu hỏi thường hỏi

**Send nhưng không thấy gì?** → Check dot host: OFFLINE means agent chết.
Check `logs/agent.log` trên máy A hoặc chạy `scripts\health-check.ps1`.

**Session ERROR ngay khi tạo?** → Provider CLI chưa cài/chưa login trên máy A
(`claude --version` / `codex login status`), hoặc project working_dir sai.

**Output trống?** → Session mới tạo, chưa có event. Gửi prompt trước.

**Muốn xem lịch sử dài?** → OUTPUT sheet giữ N ngày (`output_retention_days`);
scroll up trong sidebar hoặc đọc sheet trực tiếp.