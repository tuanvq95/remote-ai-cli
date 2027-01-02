# Review Sprint Plan và kế hoạch triển khai remote-ai-cli

**Triển khai đang bị chặn tại `3b9ea9e` trên `bang-dev/planing`.** Đường POST hợp lệ của Web App phụ thuộc vào API Sheet cần ngữ cảnh của trang tính đang mở. Chốt bản sửa trước đợt deploy kiểm thử. Trạng thái chạy pytest, Node, script Windows, smoke test và theo dõi 24 giờ của lượt review này đều là `NOT RUN`.

Kế hoạch dùng đặc tả v3.0 cho một người dùng, một Google Sheet cá nhân và một agent Windows. Client thao tác qua Sheet, Apps Script chuyển lệnh đến AI Server, AI Server chạy Claude/Codex và giữ trạng thái trong SQLite. Fixture là Sheet, checkout Windows, DB và thư mục dự án riêng chứa dữ liệu mẫu. [Đặc tả v3.0](../.claude/.task/main.md#L6), [Sprint Plan](../.claude/.task/sprints/SPRINT_PLAN.md#L6)

## Phát hiện cần xử lý

| Mức | Bằng chứng và tác động | Việc cần đạt trước khi đóng mốc |
| --- | --- | --- |
| **Blocker · Web App** | Sau khi token hợp lệ, `doPost` đi qua `withStore` và `getActiveSpreadsheet()`. Google ghi rõ phương thức này không khả dụng khi bound script chạy dưới dạng Web App. Request sai token trả về sớm, còn contract test giả lập luôn có active Sheet. Vì vậy setup trong editor và ca sai token có thể qua trong khi `sync` thật lỗi, khiến agent thoát ở preflight. [WebAppApi](../appsscript/WebAppApi.js#L21), [DataStore](../appsscript/DataStore.js#L11), [Bridge test](../tests/appsscript_bridge.mjs#L89), [Agent startup](../src/remote_ai_cli/agent_main.py#L111), [Quy tắc của Google](https://developers.google.com/apps-script/guides/bound#special_methods) | Chủ Sheet lưu ID fixture vào Script Properties khi chạy `setupRai`. Nhánh Web App mở đúng ID cấu hình bằng `openById` sau xác thực và dùng cùng đối tượng Sheet cho lưu trữ, bố cục, render. `onEdit` tiếp tục dùng Sheet của sự kiện và quyền của simple trigger. Bổ sung ca contract thiếu active Sheet, ID thiếu/sai và ca setup, sync, claim hợp lệ. Chốt bằng POST thành công trên URL `/exec`. [Simple triggers](https://developers.google.com/apps-script/guides/triggers#restrictions), [SpreadsheetApp.openById](https://developers.google.com/apps-script/reference/spreadsheet/spreadsheet-app#openbyidid) |
| **High · Phục hồi lệnh** | Có hai cửa sổ treo xác định từ mã. Nếu agent dừng sau khi insert SQLite `PENDING` và trước khi claim, lần poll sau bỏ qua bản ghi đã tồn tại, kể cả sau TTL. Nếu agent dừng sau dispatch prompt, SQLite có thể đã ghi `DONE` trong khi Sheet vẫn `RUNNING`. Boot chỉ xử lý `CLAIMED` và `WAITING_APPROVAL`, còn Web App chỉ trả các dòng `PENDING`. [CommandRepository](../src/remote_ai_cli/repositories.py#L29), [Poll](../src/remote_ai_cli/agent_core.py#L201), [Boot](../src/remote_ai_cli/agent_core.py#L166), [Kết thúc turn](../src/remote_ai_cli/agent_core.py#L285), [Hàng đợi Web App](../appsscript/WebAppApi.js#L120) | Bổ sung hai ca hồi quy ở lớp agent/contract. Lệnh chắc chắn chưa gửi được xử lý theo TTL hoặc kết thúc với lý do rõ ràng. Lệnh đã gửi nhưng mất kết quả kết thúc với lỗi phục hồi phản ánh đúng trên Sheet và có số lượt dispatch lại bằng 0. Xác nhận bằng restart giữa turn trên fixture. |
| **High · Tín hiệu health** | `health-check.ps1` POST `{}` và coi body có chữ `success` là reachable, kể cả `success: false`. Hướng dẫn vận hành diễn giải exit 0 là khỏe. Điều kiện log phải mới trong 120 giây cũng có thể báo lỗi lúc agent rảnh vì heartbeat thành công chưa ghi log INFO định kỳ. [Health script](../scripts/health-check.ps1#L30), [Dò Web App](../scripts/health-check.ps1#L82), [Heartbeat](../src/remote_ai_cli/agent_core.py#L761), [Installation](installation.md#L41) | Trước nghiệm thu vận hành, health phải kiểm JSON của `sync` có xác thực, heartbeat mới và đúng instance. Ca token sai, HTML và lỗi ứng dụng phải báo lỗi. Ca idle có heartbeat mới phải đạt dù file log yên. Xác nhận cả luồng từ `F2` đến trả lời khi smoke. |
| **High · Nâng cấp và rollback** | `upgrade.ps1` tiếp tục sau lỗi backup hoặc pull. Agent cũ vẫn có thể chạy khi repo và dependency thay đổi. Hướng dẫn rollback cuối script chỉ khôi phục SQLite, chưa quay lại phiên bản ứng với AI Server và Web App. `setupRai` trong editor cũng xóa các tab cũ theo tên. [Upgrade](../scripts/upgrade.ps1#L10), [Rollback hiện tại](../scripts/upgrade.ps1#L33), [Setup](../appsscript/Setup.js#L12) | Dừng đúng agent fixture trước khi thay mã. Kiểm tra bản sao SQLite có thể mở và khớp dữ liệu mẫu. Chặn upgrade khi backup hoặc cập nhật mã thất bại. Diễn tập khôi phục cùng cặp phiên bản Windows và Apps Script, kiểm lịch sử Sheet nếu thao tác setup đã đổi dữ liệu hoặc bố cục. |
| **High · Tách môi trường Windows** | `install.ps1` dùng tên task cố định `RAI-Agent` và cập nhật action nếu tên đã tồn tại. `stop-agent.ps1` tìm các Python process theo chuỗi `remote_ai_cli`, không theo checkout. Đăng ký mới dùng `AtLogOn` với phiên đăng nhập tương tác. [Install](../scripts/install.ps1#L48), [Stop](../scripts/stop-agent.ps1#L12), [Trigger đăng nhập](https://learn.microsoft.com/en-us/powershell/module/scheduledtasks/new-scheduledtasktrigger#-atlogon) | Dùng máy/VM Windows riêng cho ca install, stop, restart, upgrade. Khi cài, kiểm principal, trigger, working directory và runner thực tế. Tiêu chí auto-start của script hiện tại là agent tự lên sau reboot **và đăng nhập** tài khoản AI Server. |

## Đối chiếu Sprint Plan với deploy

| Sprint | Điểm cần cập nhật | Điều kiện đóng |
| --- | --- | --- |
| **S0 · Thử rủi ro** | S0-1 ghi test untracked nhưng test đã có trong Git tại snapshot. Gộp bằng chứng của S0-2 POST/độ trễ và S0-3 onEdit/lock vào cùng lượt đo trên Sheet fixture của S2. S0-4 Claude headless nhận duyệt giữa turn và S0-5 trần quyền thực tế được xác nhận ở ca CLI. [Checklist S0](../.claude/.task/sprints/SPRINT_PLAN.md#L19) | Có kết quả cho từng spike, gồm phương án duyệt của Claude. Ghi rõ bản CLI và account Windows đã dùng. |
| **S1 · Sửa lỗi lõi** | Các số test, lint và type check là kết quả ghi ở thời điểm sprint. Khi chốt ứng viên deploy, ghi kết quả mới theo SHA đang được kiểm. [Checklist S1](../.claude/.task/sprints/SPRINT_PLAN.md#L29) | Cài được package, import entry point và chạy suite trên đúng revision. Whitelist, output, approval và SQLite có bằng chứng hồi quy. |
| **S2 · Trang tính và Web App** | Sửa S2-2, S2-3, S2-6 từ menu, ô `B2` và ba tab view sang chạy `setupRai` từ editor, một tab `Điều khiển` có ba vùng, ô `F2`, tab `_data` ẩn. Lấy token từ Script Properties. [Checklist S2](../.claude/.task/sprints/SPRINT_PLAN.md#L41), [Deploy Apps Script](appsscript-deploy.md#L19), [Setup](../appsscript/Setup.js#L139) | Ca token sai bị từ chối, token đúng trả JSON thành công. Sửa ô thật bằng trình duyệt, `/help` có phản hồi, lệnh nhập tạo đúng một dòng và có thời gian POST ghi nhận. |
| **S3 · Nối Agent với Claude** | S3-5 cần mô tả target là `session_id` của Sheet đang mở. S3-7 còn ghi fallback Sheets API, trong khi entry point hiện chỉ dựng Apps Script transport. [Checklist S3](../.claude/.task/sprints/SPRINT_PLAN.md#L57), [Chọn session](../appsscript/Commands.js#L25), [Transport](../src/remote_ai_cli/agent_main.py#L55) | AI Server đọc cấu hình fixture, nhận lệnh từ Sheet, Claude thật tạo session, trả lời hai lượt, ngắt và đóng được. |
| **S4 · Codex và duyệt hành động** | Codex mặc định dùng `approval_policy: never`, ca duyệt cần `on-request`. Claude hiện có `resolve_approval` no-op. Nếu S0-4 xác nhận giới hạn này, áp dụng phương án dự phòng của Sprint Plan và ghi rõ Codex có duyệt giữa turn, Claude dùng `permission_mode`. [Checklist S4](../.claude/.task/sprints/SPRINT_PLAN.md#L73), [Config Codex](../config.yaml#L80), [Claude provider](../src/remote_ai_cli/providers/claude_provider.py#L156) | Codex thật xử lý `/ok`, `/no`, hết hạn và `/resume`. Hai session giữ đúng prompt và quyết định của mình. Ghi kết quả Claude theo các chế độ được kiểm tra. |
| **S5 · Ổn định và triển khai** | Bổ sung điều kiện kiểm lệnh treo sau restart, health có xác thực, phạm vi của script Windows, phục hồi từ bản sao và cách ghi quota. [Checklist S5](../.claude/.task/sprints/SPRINT_PLAN.md#L86), [Cài đặt](installation.md#L41), [Troubleshooting](troubleshooting.md#L42) | Checklist vận hành trên fixture đạt, có kết quả reboot và logon, rollback đã diễn tập, đủ cửa sổ quan sát 24 giờ. |
| **S6 · Sửa lỗi sau review** | Bổ sung S6 vào bảng Tổng quan và README. Đưa các ca giao thức, layout, whitelist, session isolation và output vào đợt nghiệm thu của cùng ứng viên. [Checklist S6](../.claude/.task/sprints/SPRINT_PLAN.md#L100), [README](../README.md#L12) | Contract suite chạy đủ và các luồng S6 liên quan đạt trên fixture đã deploy. |

## Trình tự thực hiện

### 1. Chốt ứng viên và chuẩn bị kiểm thử cục bộ

- Ghi SHA ứng viên, phiên bản Python từ 3.11, Node, Claude và Codex. Checkout review hiện chưa có `.venv` và `.env`. Chuẩn bị môi trường dev riêng cho kiểm thử. Node phải có trên PATH vì `test_contract.py` sẽ skip khi thiếu. Một số ca `test_agent_main.py` cần tìm được executable Claude/Codex dù chúng chỉ khởi tạo adapter. [Python và dev extras](../pyproject.toml#L6), [Điều kiện Node](../tests/test_contract.py#L26), [Khởi tạo provider](../tests/test_agent_main.py#L34)
- Sửa luồng Web App và phục hồi lệnh theo bảng phát hiện. Cập nhật tài liệu deploy và Sprint Plan theo hành vi đã triển khai. Kiểm import và ca chức năng tương ứng sau mỗi bản sửa. Chuẩn bị bản sửa health và upgrade trước ca vận hành. Chốt một SHA để chạy lại bộ kiểm thử ứng viên.

Các lệnh chuẩn bị dùng PowerShell tại checkout cần kiểm. Dừng bước nếu một lệnh setup trả mã lỗi. Khi cài dependency cần cache gói phù hợp hoặc kết nối đến nguồn gói đang dùng của dự án.

```powershell
Set-Location -LiteralPath 'D:\02_Working\remote-ai-cli'
$raiRun = Get-Date -Format 'yyyyMMdd-HHmmssfff'
$raiTests = Join-Path 'C:\Temps\Temp-Tests\remote-ai-cli' $raiRun
$raiBuild = Join-Path 'C:\Temps\Temp-Builds\remote-ai-cli' $raiRun
New-Item -ItemType Directory -Path $raiTests, $raiBuild -Force | Out-Null
python --version
if ($LASTEXITCODE -ne 0) { throw 'Kiểm tra Python thất bại' }
node --version
if ($LASTEXITCODE -ne 0) { throw 'Kiểm tra Node thất bại' }
Get-Command claude,codex -ErrorAction Stop
python -m venv (Join-Path $raiBuild 'venv')
if ($LASTEXITCODE -ne 0) { throw 'Tạo venv kiểm thử thất bại' }
$raiPy = Join-Path $raiBuild 'venv\Scripts\python.exe'
& $raiPy -m pip install --no-cache-dir -e '.[dev]'
if ($LASTEXITCODE -ne 0) { throw 'Cài dependency kiểm thử thất bại' }
& $raiPy -c 'import remote_ai_cli.agent_main'
```

| Kiểm thử | Lệnh tại checkout ứng viên |
| --- | --- |
| Logic và Web App giả lập | `node --test appsscript/tests/logic.test.mjs appsscript/tests/webapp.test.mjs` |
| Contract Python ↔ Apps Script | `& $raiPy -m pytest tests/test_contract.py -ra --basetemp (Join-Path $raiTests 'contract-tmp')` |
| Bộ hồi quy Python | `& $raiPy -m pytest tests -ra --basetemp (Join-Path $raiTests 'suite-tmp') --junitxml (Join-Path $raiTests 'pytest.xml')` |
| Type check và lint/format đã có | `& $raiPy -m mypy src --cache-dir (Join-Path $raiTests 'mypy-cache')`, `& $raiPy -m ruff check --no-cache src tests`, `& $raiPy -m ruff format --check --no-cache src tests` |

Kết thúc bước khi cài/import và các lệnh đã chọn đều exit 0, các ca contract bắt buộc đã thực thi và lỗi chặn đã được xử lý. Khi rà một bản sửa riêng, dùng file test theo chức năng: `test_s1_fixes.py`, `test_s3_transport.py`, `test_s4_approvals.py`, `test_s5_recovery.py`, `test_output_sync.py` hoặc `test_contract.py`. Dùng thư mục run mới cho mỗi lần thu bằng chứng. [Lệnh phát triển](../README.md#L54)

### 2. Setup và deploy Apps Script lên Sheet fixture

1. Chủ tài khoản tạo Sheet riêng tư mới, mở **Extensions → Apps Script**, đưa tám file `.js` và cấu hình manifest từ SHA ứng viên lên project tương ứng. Chạy `setupRai` trong editor, cấp quyền theo bản sửa Web App, xác nhận `Điều khiển!F2`, `_data` ẩn và Script Properties trỏ đúng Sheet. Nếu kiểm quy trình chuyển đổi Sheet cũ, chạy trên bản sao có lịch sử và lệnh mẫu đã ghi trước đó. [Danh sách file](appsscript-deploy.md#L5), [Manifest](../appsscript/appsscript.json)
2. Deploy phiên bản Web App với **Execute as Me** và **Anyone** theo v3. Ghi deployment/version và SHA tương ứng. Nếu tài khoản không có tùy chọn access theo thiết kế, giữ ca deploy ở trạng thái bị chặn và ghi nguyên nhân. Agent dùng URL `/exec` của deployment đó. [Thiết lập deploy](appsscript-deploy.md#L34), [Web Apps của Google](https://developers.google.com/apps-script/guides/web#permissions)
3. Từ AI Server, thử POST sai token và POST đúng token trên Sheet trống hàng đợi. Kỳ vọng lần lượt là `success=false, error=unauthorized` và `success=true` có `server_time` cùng danh sách `commands` rỗng. Ghi thời gian lần đầu và vài lần lặp, so với timeout đang cấu hình. Dùng `curl.exe --location` để nhận JSON sau redirect, với body qua stdin. [Kiểm tra token](appsscript-deploy.md#L41), [Content Service redirect](https://developers.google.com/apps-script/guides/content#redirects), [Timeout hiện tại](../config.yaml#L4)

```powershell
$raiUrl = Read-Host 'URL /exec của Sheet fixture'
$raiCurl = @('--fail', '--silent', '--show-error', '--location', '--max-time', '30',
    '--header', 'Content-Type: application/json', '--data-binary', '@-')
$raiBad = '{"token":"invalid-fixture-token","action":"sync"}' | curl.exe @raiCurl $raiUrl
if ($LASTEXITCODE -ne 0) { throw 'POST sai token không nhận được phản hồi HTTP hợp lệ' }
($raiBad -join '' | ConvertFrom-Json) | Select-Object success,error

$raiCred = [pscredential]::new('rai-fixture', (Read-Host 'AGENT_TOKEN fixture' -AsSecureString))
$raiBody = @{
    token = $raiCred.GetNetworkCredential().Password
    action = 'sync'
    host_id = 'rai-fixture'
    heartbeat = $true
} | ConvertTo-Json -Compress
$raiTime = Measure-Command { $raiReply = $raiBody | curl.exe @raiCurl $raiUrl }
$raiCurlExit = $LASTEXITCODE
Remove-Variable -Name raiBody,raiCred
if ($raiCurlExit -ne 0) { throw 'POST đúng token không nhận được phản hồi HTTP hợp lệ' }
($raiReply -join '' | ConvertFrom-Json) | Select-Object success,error,server_time,@{n='command_count';e={ $_.commands.Count }}
$raiTime.TotalMilliseconds
```

4. Từ giao diện Sheet, nhập `/help` vào `F2`, thử prompt khi chưa có session và nhập `/projects` để thấy đúng một dòng chờ. Sửa ô trực tiếp để chạy simple trigger. Trong ca transport/lock, quan sát lệnh khi polling và onEdit gần nhau, đối chiếu đúng một `row_id` và đúng một lượt xử lý. Runtime hiện claim tại SQLite, còn `claim` của Web App là action cần giữ nhất quán với hợp đồng đang công bố. [OnEdit](../appsscript/OnEdit.js#L17), [Agent claim](../src/remote_ai_cli/agent_core.py#L256), [Web App claim](../appsscript/WebAppApi.js#L188)

Kết thúc bước khi cả hai POST đúng kỳ vọng và `onEdit` ghi được lệnh trên Sheet fixture thật. Nếu request hợp lệ lỗi, kiểm bản deploy, quyền chủ tài khoản và Sheet ID trước khi đưa AI Server vào chạy.

### 3. Setup AI Server và smoke từ Client

1. Trên Windows fixture, checkout đúng SHA và mở PowerShell tại thư mục gốc. Đảm bảo tên task `RAI-Agent` và agent process trên máy fixture thuộc lượt kiểm này. Cài bằng `powershell.exe -ExecutionPolicy Bypass -File .\scripts\install.ps1`. Script tạo `.venv` runtime với dependency thường, thực hiện import và đăng ký task. Dùng tài khoản Windows mà task sẽ chạy để kiểm executable và đăng nhập provider. Cả hai adapter mặc định bật và dò CLI khi agent khởi tạo. Nếu cơ chế dò không tìm được binary phù hợp, đặt `agent.claude.exe` hoặc `agent.codex.exe` theo đường dẫn thực tế của fixture. [Install](../scripts/install.ps1#L19), [Cấu hình provider](../config.yaml#L68), [Runtime](../src/remote_ai_cli/agent_main.py#L28)
2. Điền URL và token fixture vào `.env` của checkout AI Server. Đặt `host.id` riêng, đồng nhất với `host_id` dùng ở bước POST. Thêm `agent.projects` với ID `rai-fixture` và `working_dir` tuyệt đối của thư mục mẫu. Ràng buộc `project_root_dirs` vào fixture. Bật `on-request` cho ca duyệt Codex, khai báo chế độ Claude theo ca S0-4/S0-5. Giữ token trong Script Properties và `.env`. [Installation](installation.md#L25), [Config](../config.yaml#L38)
3. Kiểm lần đầu bằng `.\.venv\Scripts\python.exe -m remote_ai_cli.agent_main` để thấy lỗi khởi tạo và xác nhận heartbeat. Dùng một runner trên AI Server. Kết thúc phiên foreground rồi chạy các lệnh dưới đây để kiểm ca Scheduled Task.

```powershell
$raiTask = Get-ScheduledTask -TaskName RAI-Agent -ErrorAction Stop
$raiTask.Principal | Select-Object UserId,LogonType
$raiTask.Triggers | Select-Object Enabled,UserId
$raiTask.Actions | Select-Object Execute,Arguments,WorkingDirectory
```

Sau khi xác nhận action trỏ tới runner fixture, khởi động và đợi heartbeat đầu tiên rồi chạy health.

```powershell
Start-ScheduledTask -TaskName RAI-Agent
Get-ScheduledTaskInfo -TaskName RAI-Agent
powershell.exe -ExecutionPolicy Bypass -File .\scripts\health-check.ps1
```

| Ca từ ô `F2` | Kết quả cần ghi |
| --- | --- |
| **Claude, vòng đời session** | `/projects` chỉ trả các dự án cấu hình. `/new rai-fixture claude smoke-claude` mở session. Gửi hai prompt mẫu, lượt hai kiểm tra context lượt một. `/status` phản ánh turn. Dùng `/stop` khi turn đang chạy, sau đó gửi prompt mới, `/end` và `/resume`. Lịch sử, trạng thái và output đúng session. |
| **Codex, vòng đời và duyệt** | `/new rai-fixture codex smoke-codex`, prompt và resume hoạt động. Dùng thao tác vô hại trong fixture mà CLI thực sự yêu cầu duyệt. Ba lượt riêng cho `/ok`, `/no` và hết hạn. Ghi quyết định ở Sheet, event provider, audit và tác động thực tế trong fixture. Nếu CLI chưa phát yêu cầu thì ca duyệt vẫn `NOT RUN`. |
| **Hai session, trần quyền** | Dùng `/open <số>` theo số hiện trên Sheet. Mỗi session nhận marker và approval của chính nó. Thử mode trong mức cho phép và mode cao hơn cấu hình fixture, mode sau bị từ chối. Dự án thử nằm ngoài whitelist bị từ chối, lệnh sai có thông báo tại Sheet. Claude dùng kết quả spike để chốt hành vi quyền thực tế. |
| **Bố cục, lệnh mẫu và ghi chú** | Gửi lệnh mẫu vô hại có `{noidung}`, ghi chú vào lịch sử, kiểm output dài được chia dòng và nội dung giống công thức hiển thị dưới dạng chữ. Khởi động lại agent để chạy action `setup`, đối chiếu bố cục được phục hồi, ghi chú và lệnh mẫu còn đủ. |

Kết thúc bước khi thời gian heartbeat cập nhật, `/new` và prompt đều đi hết vòng Sheet → agent → provider → Sheet, nhánh duyệt đã có bằng chứng và các ca kiểm quyền không vượt trần cấu hình. [User Guide](user-guide.md#L21), [Điều kiện hoàn thành v3](../.claude/.task/main.md#L119)

### 4. Kiểm tra vận hành và diễn tập rollback

| Ca | Cách chạy và điều kiện đạt |
| --- | --- |
| **Mất mạng và TTL** | Gián đoạn kênh tới Web App trên fixture sau khi có output trong SQLite. Sau khi nối lại, lịch sử về đủ và mỗi output xuất hiện một lần. Để một lệnh mẫu chờ qua TTL đang cấu hình rồi kết nối lại, xác nhận Sheet báo quá hạn và số lượt thực thi bằng 0. |
| **Dừng, crash và reboot** | Chạy `scripts\stop-agent.ps1` trên máy fixture và xác nhận đúng task/process đã dừng. Start lại. Kiểm watchdog bằng sự cố có kiểm soát khi một turn hoặc approval đang chờ, rồi đối chiếu hai cửa sổ phục hồi lệnh ở trên. Reboot và đăng nhập principal đã ghi. Xác nhận một agent, heartbeat mới, lệnh cũ về trạng thái cuối phù hợp, lệnh đã dispatch chạy lại 0 lần và session tiếp tục qua `/resume`. |
| **Health và nâng cấp** | Chạy ca token sai, lỗi ứng dụng, idle có heartbeat mới và luồng `F2` thành công. Sau khi sửa đường upgrade, diễn tập `scripts\upgrade.ps1` trên cặp phiên bản fixture đã chốt. Kiểm bản sao SQLite mở được, giữ thời điểm và dữ liệu mẫu cần khôi phục. Kiểm đường backup/pull lỗi làm quy trình dừng. Sau rollback, chạy lại health, một prompt và kiểm lịch sử. |
| **Theo dõi 24 giờ** | Bắt đầu sau khi smoke và vận hành đạt. Dùng nhịp poll/heartbeat của ứng viên với các khoảng hoạt động và idle. Đối chiếu số lần `doPost`, thời gian xử lý, timeout, retry và lỗi quota với Apps Script Executions và log đã lược bí mật. Theo dõi cả `agent.log` và `agent-stdout.log`. Đạt khi đủ 24 giờ, không có lỗi quota hoặc lỗi chặn chưa xử lý, và ca cuối cửa sổ vẫn nhận/trả lệnh được. |

Để diễn tập rollback, ghi cặp SHA Windows và version Apps Script đã smoke, cùng bản sao SQLite, cấu hình đã lược bí mật và trạng thái dữ liệu Sheet cần giữ. Dừng agent fixture, phục hồi DB từ bản sao SQLite hợp lệ khi đã đóng kết nối cũ, chọn lại ứng viên Windows tương ứng và phiên bản deploy Apps Script đã ghi. Khôi phục mã và manifest trong Apps Script editor về cùng phiên bản để `onEdit` và Web App dùng cùng giao thức. Nếu setup đã biến đổi tab/dữ liệu, phục hồi từ bản sao Sheet hoặc lịch sử phiên bản phù hợp. Xác nhận lại Sheet ID, URL và token tại deployment sau rollback, rồi chạy ca health, `onEdit` và prompt. Trong lần cài đầu, diễn tập khôi phục trên fixture giữa hai phiên bản đã biết để có bằng chứng trước khi nâng cấp đích sử dụng. [SQLite Backup API](https://www.sqlite.org/backup.html), [Mã trong editor và Web App versioned](https://developers.google.com/apps-script/concepts/deployments#deployment_types)

Ghi quota theo đúng loại tài khoản và chỉ số thực sự có trong dashboard. Đối chiếu lỗi ứng dụng với log agent vì dashboard đo lỗi thực thi do ngoại lệ không được bắt. Các giới hạn dựa theo từng dịch vụ của Google. [Apps Script Dashboard](https://developers.google.com/apps-script/guides/dashboard#monitor_projects), [Apps Script quotas](https://developers.google.com/apps-script/guides/services/quotas)

### 5. Nghiệm thu và chốt Sprint Plan

- Người chạy lưu bằng chứng theo từng ca tại `C:\Temps\Temp-Tests\remote-ai-cli\<run>`. Ghi SHA, version deploy, phiên bản CLI, thời gian có múi giờ, lệnh hoặc thao tác, kết quả mong đợi, kết quả quan sát, `PASS / FAIL / NOT RUN` và đường dẫn log đã ẩn thông tin nhạy cảm. Dùng `command_id`, `session_id` và timestamp để đối chiếu Sheet với log AI Server khi cần.
- Chủ dự án xác nhận tiêu chí đóng từng sprint, các kết quả S0-4/S0-5 và kết quả toàn luồng v3. Giữ sprint mở nếu còn ca bắt buộc `FAIL` hoặc `NOT RUN`. Với lỗi chặn, sửa trên ứng viên, chạy lại ca lỗi và kiểm lại luồng phụ thuộc. Khi thay mã/cấu hình ảnh hưởng tới polling, recovery hoặc tích hợp, bắt đầu lại cửa sổ quan sát của ứng viên đó. [Quy tắc đóng sprint](../.claude/.task/sprints/SPRINT_PLAN.md#L17), [Điều kiện hoàn thành v3](../.claude/.task/main.md#L119)
- Sau khi chủ dự án chốt đích dùng hằng ngày, áp dụng đúng cặp phiên bản đã kiểm qua sequence deploy và chạy lại health, heartbeat, một prompt đầu-cuối trên đích đó. Với cấu hình hoặc loại tài khoản khác fixture, kiểm lại tiêu chí bị ảnh hưởng trước khi công bố hoàn tất. Thời gian theo dõi tối thiểu đã biết là **24 giờ sau khi qua các ca smoke và vận hành**.
