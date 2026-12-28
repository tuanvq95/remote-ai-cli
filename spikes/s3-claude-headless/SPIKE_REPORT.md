# Spike Report: Claude Code Headless (S3 — điều kiện tiên quyết cho M06)

**Ngày:** 2026-12-28 · **CLI version:** 2.1.356 · **Máy:** Windows 11

## Câu hỏi

Có thể điều khiển Claude Code **không cần PTY thuần** (không cần đọc ANSI để đoán trạng thái) bằng headless mode + structured JSON không?

## Kết luận: ✅ CÓ — thiết kế M06 dùng headless mode, PTY chỉ là fallback

## Bằng chứng

### 1. Single-shot có structured output
```
claude -p "..." --output-format stream-json --verbose
```
- Nhận `{"type":"system","subtype":"init", "session_id":"5ec62bc7-..."}` ngay khi khởi động.
- Kết thúc bằng `{"type":"result", "result":"...", "session_id":"...", "is_error":false}`.
- **Trạng thái turn có cấu trúc** (`stop_reason`, `is_error`, `num_turns`) — không cần regex ANSI.

### 2. Resume session hoạt động (quyết định E2E-07)
```
claude -p "prompt 2" --resume 5ec62bc7-... --output-format json
```
- Bot trả lời đúng nội dung câu hỏi đầu tiên trong session cũ → **context được giữ**.
- `session_id` giữ nguyên sau resume → có thể resume lại nhiều lần.

### 3. Background sessions có sẵn trong CLI
```
claude --bg / claude attach / logs / stop / rm / agents
```
- `--bg` trả về id ngay; `--resume <id>` chạy lại session đó ở background.
- → Không cần tự quản lý process pool phức tạp cho multi-session.

### 4. Các flag quan sát được cho adapter
| Nhu cầu (M06) | Flag | Ghi chú |
|---|---|---|
| Output realtime từng chunk | `--include-partial-messages` + `stream-json` | chỉ hoạt động với `-p` |
| Multi-prompt vào 1 phiên | `--resume <session_id>` | đã verify |
| Interrupt | `--input-format stream-json` (control messages) | capabilities có `interrupt_*_v1` |
| Permission handling | `--permission-mode`, `--allowedTools`, hooks | cần spike sâu hơn ở M06 |
| Giới hạn tool | `--allowedTools "Read Grep"` | an toàn cho remote |

### 5. Spike 2 — Interrupt hoạt động (đã verify bằng `spike2_interrupt.py`)

Protocol stdin discovered by probe (`spike2b_probe.py`):
- Với `--input-format stream-json`, CLI **bỏ qua positional prompt**, đợi message trên stdin từng dòng JSON:
  `{"type":"user","message":{"role":"user","content":[{"type":"text","text":"..."}]}}`
- Interrupt: `{"type":"control_request","request_id":"...","request":{"subtype":"interrupt"}}`
- Kết quả đo được: turn đang chạy bị abort, nhận `control_response` ack, rồi
  `result` với `is_error=true, subtype=error_during_execution, terminal_reason=aborted_streaming`.
- CLI giữ process sống sau interrupt → có thể gửi prompt tiếp cùng process.

Bài học implement (áp cho adapter M06):
- Dùng **binary pipe** cho stdin/stdout của `claude.exe` — text mode trên Windows
  làm translation/break message JSON.
- Trên Windows gọi thẳng `%APPDATA%\npm\node_modules\@anthropic-ai\claude-code\bin\claude.exe`,
  không qua shim `claude`/`claude.ps1` (subprocess không tìm được).
- `stream-json` output buffered — đọc bằng `read1()` theo chunk, tự tách dòng.

## Rủi ro còn lại (đưa vào M06)

1. ~~Interrupt qua stream-json control channel~~ — ✅ đã verify (mục 5).
2. **Permission prompt khi chạy xa** — nếu prompt cần quyền mà không có ai trả lời, có thể treo. Giải pháp: `--permission-mode` cấu hình sẵn theo project + approval workflow M11. Cần spike con trong M06.
3. **Model warning trên stderr** (`unrecognized_model` qua gateway) — chỉ là log, không ảnh hưởng exit code; adapter phải tách stdout (JSON) khỏi stderr (log).

## Thiết kế adapter M06 (rút ra từ spike)

```
ClaudeProvider:
  create_session(cwd)  → chạy nothing; session_id sinh ở prompt đầu
  send_prompt(session, text):
      nếu chưa có session_id: claude -p text --output-format stream-json --include-partial-messages
      nếu có:                claude -p text --resume <sid> --output-format stream-json ...
      đọc stdout từng dòng JSON → emit events (assistant text, tool_use, result)
      parse result.session_id → lưu vào SESSIONS.provider_session_id
  interrupt(session)    → (chưa chốt: stream control vs claude stop)
  status(session)       → từ event result/is_error, không cần đoán
```

**Ưu thế so với PTY:** status detection là JSON thay vì ANSI parsing; resume miễn phí; crash isolation tự nhiên (mỗi prompt 1 process con); phù hợp cả Windows không cần ConPTY cho Claude.
**PTY vẫn cần cho:** M05 Terminal Manager chung (chạy command thường, theo dõi tiến trình) và Codex nếu app server không đủ.

---

# Spike 3: ConPTY qua pywinpty (M05 Terminal Manager)

**Ngày:** 2026-12-28 · pywinpty 3.1.2 · Windows 11 · script: `spike3_conpty.py`

## Kết quả: 7/7 PASS — ConPTY khả dụng, có 2 pitfall bắt buộc xử lý trong adapter

| Kiểm tra | Kết quả |
|---|---|
| Spawn + đọc stdout | PASS (`HELLO_CONPTY` nhận được, exitstatus=0) |
| ANSI escape trong output | PASS — có mặt, **phải strip** (đã có task M10) |
| stdin interactive (Read-Host + write) | PASS — `GOT:typed-input` về đúng |
| `sendintr()` (Ctrl+C) | PASS — process nhận interrupt rồi exit (test dùng Start-Sleep, PowerShell coi Ctrl+C là termination) |
| Isolation (terminate A không ảnh hưởng B) | PASS |

## Pitfall 1: `read()` KHÔNG block, và EOF làm busy-loop

`PtyProcess.read()` trả ngay buffered data (có thể `""`). Process chết →
`read()` trả `""` vô hạn. **Adapter phải check `isalive()` khi `read()` rỗng và break.**
Đây là bug làm treo spike lần đầu (test hang 150s).

```python
# pattern đúng cho TerminalManager reader thread
while True:
    chunk = pty.read()
    if chunk:
        handle(chunk)
    elif not pty.isalive():
        break   # EOF
    else:
        time.sleep(0.05)
```

## Pitfall 2: `wait()` không nhận timeout

`PtyProcess.wait()` signature là `wait()` — polling `isalive()` với deadline ngoài.

## API surface đã xác nhận (pywinpty 3.1.2)

- `PtyProcess.spawn(argv, cwd=None, env=None, dimensions=(rows, cols))` — classmethod, không cần AgentConfig
- `read() / write(s) / sendintr() / sendeof() / terminate() / kill()`
- `isalive() / exitstatus / setwinsize() / getwinsize()`
- Backends: `winpty.Backend.ConPTY` (mặc định) và `Backend.WinPTY`

## Hệ quả cho M05

- Terminal Manager viết trên pywinpty được, **không cần tự viết ConPTY wrapper** — task "Research Windows ConPTY" + "Implement Windows PTY adapter" giảm còn "wrap pywinpty với reader thread + crash detection".
- Claude adapter (M06) dùng headless mode (spike 1-2) **không cần ConPTY** — hai track độc lập.
- Ctrl+C semantics cần careful-test thêm với process thực sự giữ state (PowerShell Read-Host) trong M05 tests.