# Cổng máy B và gỡ giao diện ô — Kế hoạch triển khai (S9, S13)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Web App nhận lệnh từ All-in-One và trả lại hội thoại, sau đó gỡ giao diện ô trên Google Sheet.

**Architecture:** Thêm hai hành động `submit`, `view` vào `doPost`, dùng mã riêng `CLIENT_TOKEN`. Mỗi dòng trong `_data` mang số `rev`; máy B gửi `since` để chỉ nhận phần thay đổi. S9 chỉ thêm, không gỡ gì; S13 mới gỡ giao diện ô.

**Tech Stack:** Apps Script (V8), Node `node --test`, Python ≥ 3.11, pytest, mypy strict, ruff.

**Spec:** [design-aio-chat.md](../design-aio-chat.md)

**Kế hoạch đi kèm:** `All_Messenger/docs/plans/2027-01-01-claude-tab.md` (S10–S12).

## Chuẩn bị

- Nhánh: `feat/s9-aio-chat-tab`.
- Cần Python ≥ 3.11 (`py -3` trên máy này là 3.10.1). Tạo `.venv` rồi `pip install -e ".[dev]"`.
- Bộ kiểm tra đầy đủ, gọi là **CHECK** trong các task dưới đây:

```powershell
node --test appsscript/tests/logic.test.mjs appsscript/tests/webapp.test.mjs
.venv\Scripts\python.exe -m pytest tests -q
.venv\Scripts\python.exe -m mypy src
.venv\Scripts\python.exe -m ruff check src tests
.venv\Scripts\python.exe -m ruff format --check src tests
```

## Global Constraints

- Không tăng tốc độ hỏi của máy A: giữ 4 / 25 / 60 giây.
- `CLIENT_TOKEN` chỉ gọi được `submit`, `view`. `AGENT_TOKEN` chỉ gọi được `sync`, `claim`, `setup`.
- Mã không xuất hiện trong log, URL, ô Sheet, Git.
- Gửi lại cùng `command_id` không tạo lệnh thứ hai.
- Mọi lần ghi đi qua `withStore` (giữ khoá), tìm dòng theo `row_id`.
- Lịch sử giữ 7 ngày. Không xoá lệnh mẫu, ghi chú hay trang tính nào của người dùng.
- Chuỗi hiển thị cho người dùng bằng tiếng Việt.

## Review Focus

1. Tin dài hơn 45.000 ký tự: phải báo lỗi, không được cắt ngầm rồi gửi cho AI (Task 9.3).
2. Mạng đứt sau khi Web App đã nhận: app gửi lại, AI chỉ chạy một lần (Task 9.3).
3. Duyệt một yêu cầu đã hết hạn hoặc thuộc session khác: từ chối, không duyệt nhầm (Task 9.3).
4. Tạo chat mới thất bại (dự án bị gỡ khỏi máy A): lỗi phải còn nhìn thấy trong đúng cuộc chat (Task 9.3).
5. Sheet cũ chưa có cột `rev`: lần đọc đầu vẫn đủ lịch sử (Task 9.2).

---

# S9 — Cổng cho máy B

**Exit:** Task 9.6 đạt trên Google Sheet thật. Giao diện ô vẫn dùng được như cũ.

### Task 9.1: Mã riêng cho máy B

**Files:** Modify `appsscript/WebAppApi.js`, `appsscript/Setup.js`; Test `appsscript/tests/webapp.test.mjs`

**Interfaces — Produces:**
- `const ACTION_TOKENS = { sync: 'AGENT_TOKEN', claim: 'AGENT_TOKEN', setup: 'AGENT_TOKEN', submit: 'CLIENT_TOKEN', view: 'CLIENT_TOKEN' }` thay cho `WEBAPP_ACTIONS`
- `checkToken_(token, propertyName) → boolean`
- `ensureToken_(propertyName)`; `setupRai()` gọi cho cả hai tên

- [ ] **Step 1:** Sửa `loadWebApp(token)` trong test thành `loadWebApp({ agent, client })`, rồi viết test:

```js
test('each token only opens its own actions', () => {
  const ctx = loadWebApp({ agent: 'agent-tok', client: 'client-tok' });
  const call = (token, action) =>
    ctx.doPost({ postData: { contents: JSON.stringify({ token, action }) } }).getContent();
  assert.match(call('client-tok', 'sync'), /unauthorized/);
  assert.match(call('client-tok', 'setup'), /unauthorized/);
  assert.match(call('agent-tok', 'submit'), /unauthorized/);
  assert.doesNotMatch(call('client-tok', 'view'), /unauthorized/);
  assert.match(call('wrong', 'drop_tables'), /unauthorized/);
});
test('an empty CLIENT_TOKEN never matches', () => {
  const ctx = loadWebApp({ agent: 'a', client: '' });
  assert.equal(ctx.checkToken_('', 'CLIENT_TOKEN'), false);
});
```

- [ ] **Step 2:** Chạy `node --test appsscript/tests/webapp.test.mjs`. Kỳ vọng: 2 test mới FAIL.
- [ ] **Step 3:** Cài đặt. Hành động lạ: có mã hợp lệ bất kỳ thì trả `unknown action`, không thì trả `unauthorized`.
- [ ] **Step 4:** Chạy lại, kỳ vọng PASS toàn bộ; sửa test `doPost rejects unknown action` theo chữ ký mới.
- [ ] **Step 5:** Commit `feat(s9): separate token for the All-in-One client`.

### Task 9.2: Đọc hội thoại theo phần thay đổi (`view`)

**Files:** Modify `appsscript/Config.js`, `appsscript/DataStore.js`, `appsscript/WebAppApi.js`; Create `appsscript/ClientApi.js`; Modify `tests/appsscript_bridge.mjs`; Test Create `tests/test_client_api.py`

**Interfaces — Produces:**
- Cột mới `rev` ở **cuối** `MAIN_HEADERS` (`COL.REV = 24`)
- `withStore` gán `rev` mới cho mọi dòng vừa `add`/`set`, ghi Script Property `rev` **sau** khi ghi Sheet
- `handleView_(store, body, props) → object` trong `ClientApi.js`
- Bridge: op `client` (`{op: 'client', body}`) gửi `doPost` với `props.CLIENT_TOKEN`; mock có thêm `getProperties()`

Yêu cầu: `{token, action: 'view', session_id, since}`. Trả về khi không có gì mới:

```json
{"success": true, "unchanged": true, "rev": 41, "last_contact": "ISO", "server_time": "ISO"}
```

Trả về khi có thay đổi:

```json
{"success": true, "rev": 42, "last_contact": "ISO", "server_time": "ISO",
 "projects": [{"project_id": "", "name": ""}],
 "sessions": [{"session_id": "", "title": "", "provider": "", "project_id": "", "status": "", "mode": "", "last_used": "ISO"}],
 "samples": [{"name": "/review", "description": ""}],
 "active": [{"command_id": "", "session_id": "", "status": "PENDING"}],
 "approvals": [{"approval_id": "", "session_id": "", "detail": ""}],
 "commands": [{"command_id": "", "text": "", "status": "", "reply": "", "ts": "ISO"}],
 "outputs": [{"event_id": "", "command_id": "", "content": ""}]}
```

- `projects`, `sessions`, `samples`, `active` (lệnh chưa xong của mọi session), `approvals` (đang `PENDING` của mọi session) luôn là danh sách đầy đủ.
- `commands`, `outputs` chỉ của `session_id` được hỏi và có `rev > since`, theo thứ tự cũ trước. `text` lấy từ cột `title`.
- Nhánh `unchanged` chỉ đọc Script Properties, không mở spreadsheet.

- [ ] **Step 1:** Viết test trong `tests/test_client_api.py`, dùng lại `Bridge`, `Env` của `test_contract.py` (chuyển chúng sang `tests/contract_env.py` để hai file cùng import):

```python
def test_view_returns_only_changes(env):
    first = env.view(session_id=env.open_session(), since=0)
    again = env.view(session_id=env.open_session(), since=first["rev"])
    assert again["unchanged"] is True and "sessions" not in again

def test_view_after_reply_has_only_the_new_output(env): ...
    # gửi prompt, lấy rev, provider trả "xong" → outputs == [{"content": "xong", ...}], commands[0]["status"] == "DONE"

def test_view_reads_rows_written_before_rev_existed(bridge): ...
    # xoá cột rev trong _data → since=0 vẫn trả đủ commands và outputs

def test_view_unchanged_does_not_open_the_spreadsheet(bridge): ...
    # bridge đếm số lần openById: không tăng ở lần gọi thứ hai

def test_view_keeps_other_sessions_out(env): ...
    # 2 session: outputs của session B không xuất hiện khi hỏi A; active có cả hai

def test_heartbeat_moves_last_contact_without_new_rev(env): ...
```

- [ ] **Step 2:** `pytest tests/test_client_api.py -q` → FAIL.
- [ ] **Step 3:** Cài đặt. `rev` là số nguyên lưu dạng chuỗi; ô trống tính là 0; `since` không phải số tính là 0.
- [ ] **Step 4:** **CHECK** đạt.
- [ ] **Step 5:** Commit `feat(s9): incremental view for the client`.

### Task 9.3: Gửi lệnh (`submit`)

**Files:** Modify `appsscript/Commands.js`, `appsscript/OnEdit.js`, `appsscript/ClientApi.js`, `appsscript/WebAppApi.js`; Test `tests/test_client_api.py`

**Interfaces — Produces:**
- `submitCommand_(store, text, templates, ctx) → row|null`, `ctx = { commandId, openSession, shownApproval, fromClient }`. `onEdit` tự điền `ctx` từ Script Properties nên hành vi cũ không đổi.
- `handleSubmit_(store, body, templates) → { command_id, session_id, status, error, duplicate }`

Yêu cầu: `{token, action: 'submit', command_id, text, session_id | new_session: {project_id, provider, title}, approval_id?}`

Quy tắc:
- `command_id` khớp `^[A-Za-z0-9_-]{8,64}$`, sai thì `error: "command_id không hợp lệ"`.
- Đã có lệnh cùng id: trả trạng thái hiện tại, `duplicate: true`, không ghi gì.
- `text` dài hơn 45.000 ký tự: `error: "Tin quá dài (tối đa 45.000 ký tự)"`, không ghi gì.
- `new_session`: tạo lệnh `/new` id `<command_id>-new`, tạo session giữ chỗ, rồi tạo lệnh prompt id `command_id` trỏ tới session đó. `title` gộp khoảng trắng, tối đa 60 ký tự, trống thì lấy đoạn đầu của `text`.
- `/new` từ máy B thất bại: giữ session giữ chỗ với trạng thái `ERROR` và giữ lỗi trong session đó (không trả về session trước như giao diện ô).
- `/ok`, `/no` phải kèm `approval_id` đang `PENDING` và cùng `session_id`, sai thì lệnh `FAILED` với `"Yêu cầu đã hết hiệu lực"`.
- `/open` từ máy B: `FAILED` với `"Chọn cuộc chat trong danh sách bên trái"`.
- Không đọc và không đổi `open_session`.

- [ ] **Step 1:** Viết test (mỗi dòng là một test):

```python
def test_submit_same_id_runs_once(env): ...          # gửi 2 lần → provider nhận đúng 1 prompt; lần 2 duplicate is True
def test_submit_too_long_is_refused(env): ...        # 45_001 ký tự → success False/ error; _data không đổi
def test_submit_new_session_then_prompt(env): ...    # 1 request → ("start", ...) rồi ("prompt", sid, text); title == đoạn đầu
def test_new_session_title_may_have_spaces(env): ... # title "Sửa lỗi login" giữ nguyên ở session trên máy A
def test_failed_new_keeps_error_in_its_session(env): ... # project_id lạ → session ERROR, commands có lỗi
def test_submit_does_not_move_the_sheet_selection(env): ... # open_session trước và sau bằng nhau
def test_approve_needs_the_matching_request(env): ...# approval của session khác hoặc đã quyết → FAILED, provider không nhận gì
def test_approve_from_client(env): ...               # /ok đúng id → ("approval", id, "True")
def test_sample_command_expands(env): ...            # "/review a.py" → prompt "Review a.py"
```

- [ ] **Step 2:** Chạy, kỳ vọng FAIL. **Step 3:** Cài đặt. **Step 4:** **CHECK** đạt, toàn bộ test giao diện ô cũ vẫn PASS.
- [ ] **Step 5:** Commit `feat(s9): submit commands from the client`.

### Task 9.4: Lệnh không bị treo sau khi máy A khởi động lại

Hai trường hợp treo đã ghi ở `docs/sprint-deploy-test-plan.md` (mục "High · Phục hồi lệnh"). Với tab mới, lệnh treo khiến máy B hỏi mãi.

**Files:** Modify `src/remote_ai_cli/agent_core.py` (`_reconcile_boot`), `src/remote_ai_cli/repositories.py`; Test `tests/test_s5_recovery.py`

- [ ] **Step 1:** Viết test: `test_boot_requeues_command_saved_but_not_claimed` (dừng giữa lúc ghi SQLite và nhận lệnh → sau khởi động lại, lệnh còn hạn chạy đúng 1 lần, quá hạn thì `FAILED`) và `test_boot_reports_turn_lost_after_dispatch` (dừng giữa lượt → Sheet nhận `FAILED` với `"Lượt chạy bị ngắt"`, prompt không gửi lại).
- [ ] **Step 2:** Chạy; test nào đã PASS thì ghi lại là đã được sửa trước đó và không đổi code cho nó.
- [ ] **Step 3:** Cài đặt phần còn FAIL. **Step 4:** **CHECK** đạt. **Step 5:** Commit `fix(s9): recover commands stuck by a restart`.

### Task 9.5: Tài liệu và script gửi thử

**Files:** Create `scripts/client-smoke.ps1`; Modify `docs/appsscript-deploy.md`, `.claude/.task/sprints/SPRINT_PLAN.md`

- [ ] **Step 1:** `client-smoke.ps1 -Url <exec>`: hỏi `CLIENT_TOKEN` bằng `Read-Host -AsSecureString`; gọi `view`; gọi `submit` tạo chat ở dự án nhập vào với tin `Chỉ trả lời RAI_SMOKE_OK`; gọi `view` mỗi 4 giây tối đa 3 phút; in thời gian từng request và `PASS`/`FAIL`. Không in mã.
- [ ] **Step 2:** Tài liệu: thêm `ClientApi.js` vào danh sách file cần dán (thành 8 file), cách lấy `CLIENT_TOKEN`, cách chạy script.
- [ ] **Step 3:** Commit `docs(s9): deploy guide and client smoke script`.

### Task 9.6: Chạy thật (cần bạn)

- [ ] **Step 1:** Trước khi deploy bản mới, xác nhận bản hiện tại chạy thật: gõ một prompt ở ô `F2`, nhận được trả lời từ máy A.
- [ ] **Step 2:** Sao lưu Sheet (**File → Make a copy**), dán 8 file, chạy `setupRai`, tạo **New version** cho deployment.
- [ ] **Step 3:** Chạy `client-smoke.ps1` từ máy B. Kỳ vọng `PASS`. Ghi thời gian trung bình của `view` lúc không đổi và lúc có đổi vào SPRINT_PLAN.
- [ ] **Step 4:** Gõ lại một prompt ở ô `F2`. Kỳ vọng giao diện ô vẫn chạy.

---

# S13 — Gỡ giao diện ô

Chỉ bắt đầu khi S12 đã dùng thật ít nhất một tuần làm việc không phải mở Sheet.

**Exit:** Task 13.4 đạt.

### Task 13.1: Gộp tín hiệu "còn sống" vào request hỏi lệnh

**Files:** Modify `src/remote_ai_cli/transport_apps_script.py`; Test `tests/test_s3_transport.py`

**Interfaces:** `mirror_host(row)` chỉ bật cờ `_heartbeat_due`. Lần `fetch_commands()` kế tiếp gửi `heartbeat=True` rồi tắt cờ. Request lỗi thì giữ cờ.

- [ ] **Step 1:** Test: `test_heartbeat_rides_on_the_next_poll` (gọi `mirror_host` → 0 request; `fetch_commands` → 1 request có `heartbeat`), `test_heartbeat_is_kept_when_the_poll_fails`, `test_idle_hour_sends_60_requests` (giả lập đồng hồ, rảnh lâu 1 giờ → 60 request, trước đây 180).
- [ ] **Step 2:** FAIL → cài đặt → **CHECK** đạt → commit `perf(s13): send the heartbeat with the poll`.

### Task 13.2: Chuyển lệnh mẫu sang trang "Lệnh mẫu"

**Files:** Create `appsscript/Samples.js`; Modify `appsscript/Setup.js`; Test `tests/test_client_api.py`

**Interfaces:** `readSamples_(spreadsheet) → { [name]: { description, claude, codex } }` đọc trang `Lệnh mẫu` (hàng 1: `Lệnh | Mô tả | Claude | Codex`), thay `readTemplates_`. `migrateSamples_(spreadsheet)` chép từ `Điều khiển` một lần.

- [ ] **Step 1:** Test: `test_samples_move_to_their_own_sheet` (3 lệnh mẫu giữ nguyên nội dung), `test_migration_runs_once` (xoá một lệnh ở trang mới rồi chạy lại `setup` → không hiện lại), `test_sample_starting_with_equals_stays_text`.
- [ ] **Step 2:** FAIL → cài đặt → **CHECK** đạt → commit `feat(s13): keep sample commands on their own sheet`.

### Task 13.3: Gỡ giao diện ô

**Files:** Delete `appsscript/OnEdit.js`, `appsscript/Views.js`; Modify `appsscript/Setup.js`, `appsscript/WebAppApi.js`, `appsscript/Commands.js`, `appsscript/DataStore.js`, `tests/appsscript_bridge.mjs`, `tests/test_contract.py`, `src/remote_ai_cli/agent_core.py`

- `setup` đổi tên `Điều khiển` thành `Điều khiển (cũ)` và ẩn; không xoá. `Lệnh mẫu` là trang duy nhất hiển thị.
- Bỏ Script Properties `open_session`, `selected_project`, `shown_approval`, `last_input`.
- Sửa câu nhắc tới "dòng 3", "cột #", "/open" trong thông báo lỗi và `/help`.

- [ ] **Step 1:** Chuyển test trong `test_contract.py` sang `submit`/`view`. Mỗi test cũ phải được ghi vào một trong hai nhóm trong mô tả commit: **chuyển** (hành vi còn) hoặc **xoá** (chỉ kiểm bố cục ô: pickers, frozen rows, hint, history 9 dòng, double trigger, note).
- [ ] **Step 2:** Thêm `test_old_control_sheet_is_hidden_not_deleted` và `test_sync_writes_only_the_data_sheet`.
- [ ] **Step 3:** Gỡ code → **CHECK** đạt → `grep -rn "renderAll_\|onEdit\|open_session" appsscript` không còn kết quả.
- [ ] **Step 4:** Commit `refactor(s13): remove the spreadsheet UI`.

### Task 13.4: Tài liệu và nghiệm thu (cần bạn)

- [ ] **Step 1:** Cập nhật `main.md` lên 4.0 (§1, §3, §4), `user-guide.md`, `appsscript-deploy.md`, `troubleshooting.md`, `README.md`.
- [ ] **Step 2:** Sao lưu Sheet và SQLite, deploy, khởi động lại agent.
- [ ] **Step 3:** Chạy bảng nghiệm thu S13 trong kế hoạch của All_Messenger.
- [ ] **Step 4:** Theo dõi 24 giờ ở trang **Executions** của Apps Script: không có lỗi quá giới hạn; ghi số request vào SPRINT_PLAN.
- [ ] **Step 5:** Diễn tập quay lui: dán lại bản Apps Script trước S13, hiện lại trang `Điều khiển (cũ)`, gõ được một lệnh.
