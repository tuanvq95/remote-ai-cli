# Sheets Schema (T2.2)

Nguồn chân lý cho code: `src/remote_ai_cli/sheets_schema.py`.
File này là bản người đọc; nếu đổi cột phải đổi cả hai.

## Quy ước chung

- Row 1 của mỗi sheet là header, frozen.
- Thời gian: ISO8601 UTC (`2026-12-28T02:00:00+00:00`).
- `payload`/`detail` là JSON string trong cell.
- Machine **B chỉ ghi** vào COMMANDS (append, status=PENDING) và đọc OUTPUT/SESSIONS/HOSTS.
  Machine **A (agent) là writer duy nhất** cho HOSTS, SESSIONS, OUTPUT, và status của COMMANDS.
  Đây là quy tắc chống race — Apps Script không ghi đè status command.

## HOSTS

| Cột | Kiểu | Ghi chú |
|---|---|---|
| host_id | string | unique, e.g. `host-a1` |
| name | string | tên dễ đọc |
| status | enum | ONLINE / OFFLINE / ERROR — agent ghi |
| last_heartbeat | ISO8601 | agent ghi mỗi 30s |
| agent_version | string | |
| registered_at | ISO8601 | |

## PROJECTS

| Cột | Ghi chú |
|---|---|
| project_id | unique, e.g. `proj-webapp` |
| host_id | project nằm trên máy nào |
| name | |
| working_dir | đường dẫn tuyệt đối trên máy A |
| allowed | TRUE/FALSE — whitelist (security sớm, không đợi M11) |

## SESSIONS

| Cột | Ghi chú |
|---|---|
| session_id | uuid do agent sinh |
| host_id / project_id | |
| provider | `claude` \| `codex` |
| status | CREATING / RUNNING / IDLE / ERROR / CLOSED |
| title | |
| provider_session_id | id resume của CLI (Claude `--resume`, Codex thread) |
| created_at / updated_at | |

## COMMANDS — queue chính

| Cột | Ghi chú |
|---|---|
| command_id | uuid — **idempotency key** (E2E-14) |
| created_at | máy B ghi lúc tạo |
| host_id | máy A đích |
| session_id | có thể rỗng (host-level command) |
| action | CREATE_SESSION / SEND_PROMPT / INTERRUPT / TERMINATE / CLOSE_SESSION / PING |
| payload | JSON: `{"prompt": "..."}`, `{"cwd": "..."}`, ... |
| status | PENDING → CLAIMED → DONE/FAILED, hoặc EXPIRED |
| claimed_by / claimed_at | agent ghi khi claim |
| finished_at / error | agent ghi khi xong |

**Luồng trạng thái:**
```
B: append(PENDING)
A: read PENDING → batchUpdate(CLAIMED) → re-read verify → execute → DONE/FAILED
   quá TTL (mặc định 300s) vẫn PENDING → EXPIRED
```

## OUTPUT — event log

| Cột | Ghi chú |
|---|---|
| event_id | `{host_id}:{seq}` — unique |
| seq | số nguyên tăng dần theo từng host, không gap |
| stream | stdout / stderr / system |
| chunk | text ≤ 8000 ký tự (giới hạn cell ~50k, để dư cho ANSI escape) |
| synced | TRUE — agent đã flush |

Agent buffer trong RAM + SQLite (từ S2), flush batch mỗi 10s — **không** ghi từng chunk.

## APPROVALS (chi tiết ở M11/S6)

| Cột | Ghi chú |
|---|---|
| approval_id / created_at | |
| command_id | command đang chờ duyệt |
| action / detail | hành động nguy hiểm nào |
| status | PENDING / APPROVED / DENIED / TIMEOUT |
| decided_by / decided_at | |

## CONFIG

key/value đơn giản, reserved cho tham số runtime không cần redeploy.

## Ước lượng dung lượng

Sheets thực dụng tới vài nghìn row; OUTPUT là sheet tăng nhanh nhất.
Retention policy (M10): agent xóa row OUTPUT cũ hơn N ngày bằng batchUpdate —
sẽ cài ở S5. Với 8000 ký tự/chunk, 10k row ≈ vài chục MB — Sheets vẫn chịu được,
nhưng cần theo dõi.