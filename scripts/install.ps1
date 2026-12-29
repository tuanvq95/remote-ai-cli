# Remote AI Controller 窶・Machine A installation (M13)
# Run once per deployment from an elevated-or-not PowerShell:
#   powershell -ExecutionPolicy Bypass -File scripts\install.ps1
# Idempotent: safe to re-run (upgrade path).

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

Write-Host "=== Remote AI Controller install ===" -ForegroundColor Cyan

# 1. Python check ---------------------------------------------------------
$py = Get-Command python -ErrorAction SilentlyContinue
if (-not $py) { Write-Error "Python not found on PATH. Install Python 3.11+ first."; exit 1 }
$ver = & python -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')"
Write-Host "Python: $ver"
if ([version]$ver -lt [version]"3.11") { Write-Error "Python 3.11+ required (found $ver)"; exit 1 }

# 2. Virtualenv + deps ------------------------------------------------------
if (-not (Test-Path ".venv\Scripts\python.exe")) {
    Write-Host "Creating virtualenv..."
    & python -m venv .venv
}
Write-Host "Installing dependencies..."
& .venv\Scripts\python.exe -m pip install --quiet --upgrade pip
& .venv\Scripts\python.exe -m pip install --quiet -e .
if ($LASTEXITCODE -ne 0) { Write-Error "pip install failed"; exit 1 }

# 3. .env -------------------------------------------------------------------
if (-not (Test-Path ".env")) {
    Copy-Item ".env.example" ".env"
    Write-Warning ".env created from .env.example 窶・fill RAI_WEBAPP_URL + RAI_AGENT_TOKEN before starting!"
    Write-Warning "See docs/appsscript-deploy.md (deploy Web App, copy URL + token)."
} else {
    Write-Host ".env already present 窶・kept."
}

# 4. Runtime dirs -------------------------------------------------------------
foreach ($d in @("data", "logs", "backups", "credentials")) {
    if (-not (Test-Path $d)) { New-Item -ItemType Directory $d | Out-Null }
}

# 5. Health check (no network needed 窶・just imports + config parse) -----------
Write-Host "Running import/health check..."
& .venv\Scripts\python.exe -c "import remote_ai_cli.agent_main; print('imports OK')"
if ($LASTEXITCODE -ne 0) { Write-Error "Health check failed"; exit 1 }

# 6. Task Scheduler registration ----------------------------------------------
$taskName = "RAI-Agent"
$pythonw = Join-Path $Root ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $pythonw)) { $pythonw = Join-Path $Root ".venv\Scripts\python.exe" }
$runner = Join-Path $Root "scripts\run-agent.ps1"

$existing = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
if ($existing) {
    Write-Host "Scheduled task '$taskName' exists 窶・updating action."
    $action = New-ScheduledTaskAction -Execute "powershell.exe" `
        -Argument "-ExecutionPolicy Bypass -WindowStyle Hidden -File `"$runner`"" `
        -WorkingDirectory $Root
    Set-ScheduledTask -TaskName $taskName -Action $action | Out-Null
} else {
    Write-Host "Registering scheduled task '$taskName' (logon + 1-min restart on failure)..."
    $action = New-ScheduledTaskAction -Execute "powershell.exe" `
        -Argument "-ExecutionPolicy Bypass -WindowStyle Hidden -File `"$runner`"" `
        -WorkingDirectory $Root
    # Trigger 1: at logon. Trigger 2 is added via repetition in settings.
    $trigger = New-ScheduledTaskTrigger -AtLogOn
    $settings = New-ScheduledTaskSettingsSet `
        -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -RestartInterval (New-TimeSpan -Minutes 1) -RestartCount 9999 `
        -ExecutionTimeLimit (New-TimeSpan -Seconds 0)
    $principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive
    Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger `
        -Settings $settings -Principal $principal `
        -Description "Remote AI Controller agent (machine A)" | Out-Null
}

Write-Host ""
Write-Host "=== Install complete ===" -ForegroundColor Green
Write-Host "Next: fill .env (docs/appsscript-deploy.md), then start with:"
Write-Host "  Start-ScheduledTask -TaskName $taskName"
Write-Host "Or run manually:  scripts\run-agent.ps1"

