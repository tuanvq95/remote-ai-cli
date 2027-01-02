# Upgrade procedure (M13): pull new code, reinstall deps, restart agent.
# Backs up the SQLite DB first so a bad upgrade can be rolled back.

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

Write-Host "=== RAI upgrade ===" -ForegroundColor Cyan

# 1. Backup DB (keep last 7)
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$backupDir = Join-Path $Root "backups"
if (-not (Test-Path $backupDir)) { New-Item -ItemType Directory $backupDir | Out-Null }
$db = Join-Path $Root "data\agent.sqlite"
if (Test-Path $db) {
    $dest = Join-Path $backupDir "agent-$stamp.sqlite"
    & .venv\Scripts\python.exe -c "from remote_ai_cli.db import Database; from pathlib import Path; Database(Path(r'$db')).backup_to(Path(r'$dest'))"
    if ($LASTEXITCODE -eq 0) { Write-Host "DB backed up -> $dest" }
    # prune old backups
    Get-ChildItem $backupDir -Filter "agent-*.sqlite" |
        Sort-Object LastWriteTime -Descending | Select-Object -Skip 7 |
        Remove-Item -Force
}

# 2. Pull (if git repo) + reinstall
if (Test-Path (Join-Path $Root ".git")) {
    git pull --ff-only
    if ($LASTEXITCODE -ne 0) { Write-Warning "git pull failed - continuing with current code" }
}
& .venv\Scripts\python.exe -m pip install --quiet -e .
if ($LASTEXITCODE -ne 0) { Write-Error "pip install failed"; exit 1 }
# Only the icon depends on it: manager.cmd works without.
try { & (Join-Path $Root "scripts\build-manager.ps1") } catch { Write-Warning "Manager window icon not updated (close the window first): $_" }

# 3. Restart
Write-Host "Restarting agent..."
& powershell -ExecutionPolicy Bypass -File (Join-Path $Root "scripts\stop-agent.ps1")
Start-Sleep -Seconds 2
Start-ScheduledTask -TaskName "RAI-Agent"
Write-Host "=== Upgrade complete ===" -ForegroundColor Green
Write-Host "Rollback if needed: stop agent, restore backups\agent-$stamp.sqlite over data\agent.sqlite, restart."