# Stop the agent: drop the stop flag, stop the scheduled task, kill processes.
# Order matters: flag first so the watchdog loop exits instead of restarting.

$ErrorActionPreference = "SilentlyContinue"
$Root = Split-Path -Parent $PSScriptRoot
$flagDir = Join-Path $Root "data"
if (-not (Test-Path $flagDir)) { New-Item -ItemType Directory $flagDir | Out-Null }
$stopFlag = Join-Path $flagDir "stop.flag"

"stopped $(Get-Date -Format o)" | Set-Content $stopFlag

# Stop scheduled task (does not delete it — install.ps1 can re-enable).
Stop-ScheduledTask -TaskName "RAI-Agent"

# Kill any lingering agent processes (python running agent_main).
Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" |
    Where-Object { $_.CommandLine -match "remote_ai_cli" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force }

# Codex app-server children die with the agent, but clean strays anyway.
Get-Process codex -ErrorAction SilentlyContinue | Stop-Process -Force

Write-Host "Agent stopped. Start again with: Start-ScheduledTask -TaskName RAI-Agent"