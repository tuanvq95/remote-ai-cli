# Agent runner: launches rai-agent with a watchdog loop.
# Used by Task Scheduler (hidden window). Exit only when stop.flag exists
# or the venv python is gone — crashes auto-restart after 5s.

$ErrorActionPreference = "SilentlyContinue"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
$stopFlag = Join-Path $Root "data\stop.flag"
$python = Join-Path $Root ".venv\Scripts\python.exe"

if (Test-Path $stopFlag) { Remove-Item $stopFlag -Force }

while ($true) {
    if (Test-Path $stopFlag) { break }
    if (-not (Test-Path $python)) {
        Add-Content (Join-Path $Root "logs\agent.log") "run-agent: python missing at $python"
        break
    }
    & $python -m remote_ai_cli.agent_main *>> (Join-Path $Root "logs\agent-stdout.log")
    if (Test-Path $stopFlag) { break }
    Start-Sleep -Seconds 5
}