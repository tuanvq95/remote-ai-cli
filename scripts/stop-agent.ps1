# Stop the agent: drop the stop flag, stop the scheduled task, kill processes.
# Order matters: flag first so the watchdog loop exits instead of restarting.

$ErrorActionPreference = "SilentlyContinue"
$Root = Split-Path -Parent $PSScriptRoot
$flagDir = Join-Path $Root "data"
if (-not (Test-Path $flagDir)) { New-Item -ItemType Directory $flagDir | Out-Null }
$stopFlag = Join-Path $flagDir "stop.flag"

"stopped $(Get-Date -Format o)" | Set-Content $stopFlag

# Stop scheduled task (does not delete it - install.ps1 can re-enable).
Stop-ScheduledTask -TaskName "RAI-Agent"

# The watchdog outlives its task, and would start a second agent next to a new one.
$runner = [regex]::Escape((Join-Path $Root "scripts\run-agent.ps1"))
Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" |
    Where-Object { $_.CommandLine -match $runner } |
    ForEach-Object { taskkill /PID $_.ProcessId /T /F 2>$null | Out-Null }

# Kill the agent with its own claude/codex children. Never by name: that would
# also kill a Codex the user is running elsewhere.
Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" |
    Where-Object { $_.CommandLine -match "remote_ai_cli\.agent_main" } |
    ForEach-Object { taskkill /PID $_.ProcessId /T /F 2>$null | Out-Null }

Write-Host "Agent stopped. Start again with: Start-ScheduledTask -TaskName RAI-Agent"