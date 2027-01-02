# Remote AI Controller - AI Server setup. Double-click setup.cmd, or run:
#   powershell -ExecutionPolicy Bypass -File scripts\install.ps1
# Safe to repeat: it keeps what works, adds projects and restarts the agent.

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $Root
$taskName = "RAI-Agent"

function Stop-Setup([string]$Message) {
    Write-Host ""
    Write-Host $Message -ForegroundColor Red
    exit 1
}

function Write-Step([string]$Text) {
    Write-Host ""
    Write-Host $Text -ForegroundColor Cyan
}

# Returns the path of a Python 3.11+, or nothing. Runs each candidate, because the
# "python" of a new Windows only opens the Store.
function Find-Python {
    $candidates = @(@("python"), @("py", "-3"))
    # Added one by one: a pipeline with a single result would add a plain string.
    foreach ($file in Get-ChildItem "$env:LOCALAPPDATA\Programs\Python\Python3*\python.exe" -ErrorAction SilentlyContinue) {
        $candidates += , @($file.FullName)
    }
    foreach ($candidate in $candidates) {
        $exe = $candidate[0]
        if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) { continue }
        $options = @($candidate | Select-Object -Skip 1)
        $found = & { $ErrorActionPreference = "SilentlyContinue"
            & $exe @options -c "import sys; print(sys.executable if sys.version_info >= (3, 11) else '')" 2>$null }
        if ($LASTEXITCODE -eq 0 -and $found) { return [string]$found }
    }
}

Write-Host "=== Cài đặt AI Server ===" -ForegroundColor Green

# 1. Python ---------------------------------------------------------------------
Write-Step "1/5  Python"
$venvPython = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $venvPython)) {
    $python = Find-Python
    if (-not $python) {
        if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
            Stop-Setup "Chưa có Python 3.11 trở lên. Cài từ https://www.python.org/downloads/ rồi chạy lại setup.cmd."
        }
        $answer = Read-Host "Chưa có Python 3.11 trở lên. Cài Python 3.13 bằng winget? (Y/n)"
        if ($answer -match "^\s*(n|k)") { Stop-Setup "Cần Python 3.11 trở lên để tiếp tục." }
        & winget install --exact --id Python.Python.3.13 --scope user
        $python = Find-Python
        if (-not $python) { Stop-Setup "Chưa cài được Python. Cài từ https://www.python.org/downloads/ rồi chạy lại setup.cmd." }
    }
    Write-Host "Dùng $python"
    & $python -m venv .venv
    if ($LASTEXITCODE -ne 0) { Stop-Setup "Không tạo được môi trường Python (.venv)." }
}
Write-Host "Sẵn sàng."

# 2. Libraries --------------------------------------------------------------------
Write-Step "2/5  Thư viện (lần đầu có thể mất vài phút)"
& $venvPython -m pip install --quiet --disable-pip-version-check -e .
if ($LASTEXITCODE -ne 0) { Stop-Setup "Không cài được thư viện. Kiểm tra mạng rồi chạy lại setup.cmd." }
foreach ($d in @("data", "logs", "backups")) {
    if (-not (Test-Path -LiteralPath $d)) { New-Item -ItemType Directory $d | Out-Null }
}
# Only the icon depends on it: manager.cmd works without.
try { & (Join-Path $Root "scripts\build-manager.ps1") } catch { Write-Host "Chưa cập nhật được icon cửa sổ quản lý. Đóng cửa sổ đó rồi chạy lại nếu cần." }
Write-Host "Sẵn sàng."

# 3. Connection and projects ---------------------------------------------------------
Write-Step "3/5  Kết nối và dự án"
& $venvPython -m remote_ai_cli.setup_wizard
if ($LASTEXITCODE -ne 0) { Stop-Setup "Cài đặt chưa xong. Chạy lại setup.cmd để tiếp tục." }

# 4. Start at logon --------------------------------------------------------------------
Write-Step "4/5  Tự chạy khi đăng nhập Windows"
$runner = Join-Path $Root "scripts\run-agent.ps1"
# conhost --headless: where Windows Terminal is the default, "-WindowStyle Hidden"
# still leaves a window in the taskbar, and closing that window ends the agent.
$action = New-ScheduledTaskAction -Execute "conhost.exe" `
    -Argument "--headless powershell.exe -ExecutionPolicy Bypass -File `"$runner`"" `
    -WorkingDirectory $Root
try {
    if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) {
        Set-ScheduledTask -TaskName $taskName -Action $action | Out-Null
    } else {
        # A logon trigger for every user would need administrator rights.
        $user = "$env:USERDOMAIN\$env:USERNAME"
        $trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
        $settings = New-ScheduledTaskSettingsSet `
            -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
            -RestartInterval (New-TimeSpan -Minutes 1) -RestartCount 999 `
            -ExecutionTimeLimit (New-TimeSpan -Seconds 0)
        $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive
        Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger `
            -Settings $settings -Principal $principal `
            -Description "Remote AI Controller agent (AI server)" | Out-Null
    }
} catch {
    Stop-Setup "Không đăng ký được tác vụ ${taskName}: $($_.Exception.Message)"
}
Write-Host "Đã đăng ký tác vụ $taskName."

# 5. Start and wait until it is connected ------------------------------------------------
Write-Step "5/5  Khởi động agent"
& (Join-Path $Root "scripts\stop-agent.ps1") 6>$null
Start-Sleep -Seconds 2
$started = (Get-Date).AddSeconds(-1)
Start-ScheduledTask -TaskName $taskName

$log = Join-Path $Root "logs\agent.log"
$isRunning = $false
for ($i = 0; $i -lt 60 -and -not $isRunning; $i++) {
    Start-Sleep -Seconds 2
    $line = Select-String -LiteralPath $log -Pattern "AgentCore running" -ErrorAction SilentlyContinue | Select-Object -Last 1
    $isRunning = $line -and [datetime]::ParseExact($line.Line.Substring(0, 19), "yyyy-MM-dd HH:mm:ss", [cultureinfo]::InvariantCulture) -ge $started
}
if (-not $isRunning) {
    foreach ($file in @("logs\agent-stdout.log", "logs\agent.log")) {
        if (Test-Path $file) { Write-Host "--- $file"; Get-Content $file -Tail 5 -Encoding UTF8 }
    }
    Stop-Setup "Agent chưa kết nối được. Xem các dòng log ở trên và docs\troubleshooting.md."
}

Write-Host ""
Write-Host "Xong. AI Server đang online và tự chạy mỗi khi đăng nhập Windows." -ForegroundColor Green
Write-Host "Giờ có thể gửi lệnh từ Google Sheet hoặc All-in-One Messenger."
Write-Host "Bật, tắt, thêm dự án, xem session và mức sử dụng: bấm đúp manager.cmd."
Write-Host "Đổi kết nối: chạy lại setup.cmd."
