# Spike Report: Codex App Server (S6 — điều kiện tiên quyết cho M07)

**Ngày:** 2026-12-28 · **CLI version:** codex-cli 0.180.0 · **Máy:** Windows 11

## Câu hỏi

Codex có điều khiển được bằng structured JSON-RPC qua stdin/stdout (không PTY,
không parse ANSI) như adapter Claude stream-json không?

## Kết luận: ✅ CÓ — `codex app-server` là JSON-RPC 2.0 newline-delimited qua stdio

## Bằng chứng

### 0. Schema chính thức có sẵn trong CLI (không cần đoan đoán protocol)

```
codex app-server generate-json-schema -o <dir>
```

Sinh ra full JSON Schema cho protocol (v1 + v2). Đây là nguồn tham chiếu
chính thức — adapter chỉ cần bám theo, không reverse-engineer.

### 1. Handshake hoạt động (spike2_handshake.py, đã chạy thật)

```
-> {"id":1,"method":"initialize","params":{"clientInfo":{"name":"remote-ai-cli","title":"RAI","version":"0.1.0"}}}
<- {"id":1,"result":{"userAgent":"remote-ai-cli/0.180.0 (...)","codexHome":"...","platformOs":"windows"}}
-> {"method":"notifications/initialized","params":{}}
-> {"id":2,"method":"thread/start","params":{"cwd":"...","approvalPolicy":"never","sandbox":"read-only"}}
<- {"id":2,"result":{"thread":{"id":"01a2bae2-...","sessionId":"01a2bae2-...", ...}}}
<- {"method":"thread/started","params":{"thread":{...}}}
```

- **Không cần auth** cho handshake + thread/start (chỉ cần auth khi turn/start gọi model).
- Process: `codex app-server` (npm shim `codex.cmd` — trên Windows cần `shell=True`
  hoặc gọi thẳng exe trong `node_modules/@openai/codex-win32-x64/vendor/...`).
- `thread.id == thread.sessionId` → một id duy nhất để resume.

### 2. Methods cần cho M07 (từ schema chính thức)

| Nhu cầu (M07) | Method | Params chính |
|---|---|---|
| Handshake | `initialize` + notification `initialized` | `clientInfo` |
| Tạo thread | `thread/start` | `cwd`, `approvalPolicy`, `sandbox`, `model?` |
| Resume thread | `thread/resume` | `threadId` (id từ lần trước — M12 recovery) |
| Gửi prompt | `turn/start` | `threadId`, `input: [{type:"text", text:...}]` |
| Interrupt turn | `turn/interrupt` | `threadId`, `turnId` |
| Approval | server→client request `item/commandExecution/requestApproval` | trả `{"decision":"accept"/"decline"/...}` |

### 3. Notifications server→client (màn hình trạng thái)

- `thread/started` — thread tạo xong
- `turn/started` / `turn/completed` — có `turn.status: completed|interrupted|failed|inProgress`
- `thread/status/changed` — `status: active|idle|waitingOnApproval|waitingOnUserInput|notLoaded|systemError`
  → **map thẳng sang ProviderStatus** (active→RUNNING, idle→IDLE, waitingOnApproval→RUNNING+pENDING_APPROVAL, systemError→ERROR)
- `item/agentMessage/delta` — `{threadId, turnId, itemId, delta}` streaming text
- `item/completed` — item hoàn tất (agentMessage có `text`, commandExecution có
  `command`, `exitCode`, `aggregatedOutput`)
- `error` — server error

### 4. Approval workflow (M11 — protocol có sẵn)

Server **request** client (chiều ngược — server hỏi client):
- `item/commandExecution/requestApproval` — `{threadId, turnId, itemId, command?, reason?}`
  → response `{"decision": "accept" | "acceptForSession" | "decline" | "cancel" | ...}`
- `item/fileChange/requestApproval`, `applyPatchApproval`, `execCommandApproval`,
  `item/permissions/requestApproval`, `item/tool/requestUserInput`

Policy chọn lúc `thread/start`: `approvalPolicy: "never" | "on-request" | "untrusted"`
- `never` — chạy tự động (unattended, như claude `dontAsk`)
- `on-request` — server hỏi approval khi cần → agent phải trả lời, đây là
  integration point của M11 approval workflow.

### 5. Bài học Windows (đã verify bằng spike3_adapter_smoke.py với adapter thật)

- npm shim `codex.cmd` cần shell; exe thật nằm ở
  `%APPDATA%\npm\node_modules\@openai\codex\node_modules\@openai\codex-win32-x64\vendor\x86_64-pc-windows-msvc\`
  (tìm `codex.exe` hoặc gọi shim với shell=True).
- Đọc stdout theo dòng (JSON-RPC message = 1 dòng JSON) — khác Claude
  (Claude buffered, đọc read1 + tự tách dòng).
- **Deadlock khi handshake từ reader thread:** nếu spawn reader thread đọc
  stdout *trước khi* gửi initialize, lần `read1()` đầu tiên có thể treo vô hạn
  trên pipe của shim Windows. Fix đã verify: đọc response handshake **inline
  (main thread) trước**, rồi mới handed pipe cho reader thread.
- `initialize` phải đăng ký pending request trước khi gửi, nếu không response
  về không có ai correlation → handshake "timeout" dù server đã trả lời.

### 5b. Smoke test adapter thật (spike3, đã chạy)

- `start()` → thread thật được tạo (`thread/start` trả id), status IDLE ✅
- `send_prompt()` → turn chạy, notification `error`/`turn/completed` về đúng
  callback ✅ (lỗi 403 vì **chưa login codex** — `codex login status` =
  "Not logged in"; pipeline hoạt động, chỉ cần auth để gọi model)
- `interrupt()` no-op khi idle ✅, `close()` sạch ✅

### 6. Thiết kế adapter M07 (từ spike này)

- 1 process `codex app-server` cho **tất cả session** (server đa thread) —
  khác Claude (1 process/session). Mỗi session = 1 threadId.
- Reader thread duy nhất parse JSON-RPC; dispatch response theo `id`,
  notification theo `method`.
- Pending request map cho approval (server→client): `id` → callback,
  timeout theo `approval_timeout_seconds` → mặc định decline.
- provider_session_id = threadId → `thread/resume` khi cần recovery (M12).
- Trạng thái: từ `thread/status/changed` + `turn/completed`.

## Còn phải verify khi có auth (cần ChatGPT login/API key)

- turn/start thật + agentMessage delta + interrupt giữa turn.
- Approval flow thật với policy `on-request`.