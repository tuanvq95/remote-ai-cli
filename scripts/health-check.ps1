# Health check (M13): is the agent alive, and is its view of the world fresh?
# Prints a one-screen status; exit code 0 = healthy, 1 = problem.

$ErrorActionPreference = "SilentlyContinue"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
$ok = $true

Write-Host "=== RAI health check ===" -ForegroundColor Cyan

# 1. Scheduled task state
$task = Get-ScheduledTask -TaskName "RAI-Agent" -ErrorAction SilentlyContinue
if ($task) {
    Write-Host ("Task RAI-Agent: {0}" -f $task.State)
    if ($task.State -ne "Running") { $ok = $false }
} else {
    Write-Host "Task RAI-Agent: not registered (run scripts\install.ps1)" -ForegroundColor Yellow
}

# 2. Agent process
$procs = Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" |
    Where-Object { $_.CommandLine -match "remote_ai_cli" }
if ($procs) {
    Write-Host ("Agent process: running (PID {0})" -f ($procs.ProcessId -join ", "))
} else {
    Write-Host "Agent process: NOT RUNNING" -ForegroundColor Red
    $ok = $false
}

# 3. Log freshness: last line of logs/agent.log within 2 heartbeat intervals (60s+)
$logFile = Join-Path $Root "logs\agent.log"
if (Test-Path $logFile) {
    $last = Get-Item $logFile
    $ageSec = [int]((Get-Date) - $last.LastWriteTime).TotalSeconds
    if ($ageSec -lt 120) {
        Write-Host ("Log: fresh ({0}s ago)" -f $ageSec)
    } else {
        Write-Host ("Log: STALE ({0}s since last write)" -f $ageSec) -ForegroundColor Yellow
        $ok = $false
    }
    # Last error lines
    $errs = Select-String -Path $logFile -Pattern " ERROR " | Select-Object -Last 3
    if ($errs) {
        Write-Host "Recent errors:" -ForegroundColor Yellow
        $errs | ForEach-Object { Write-Host ("  " + $_.Line) }
    }
} else {
    Write-Host "Log: logs/agent.log missing (agent never started?)" -ForegroundColor Yellow
    $ok = $false
}

# 4. SQLite DB present + size
$db = Join-Path $Root "data\agent.sqlite"
if (Test-Path $db) {
    $sizeKB = [int]((Get-Item $db).Length / 1KB)
    Write-Host ("SQLite: data/agent.sqlite ({0} KB)" -f $sizeKB)
} else {
    Write-Host "SQLite: data/agent.sqlite missing" -ForegroundColor Yellow
    $ok = $false
}

# 5. Stop flag left over?
if (Test-Path (Join-Path $Root "data\stop.flag")) {
    Write-Host "Note: data/stop.flag exists — agent will not auto-restart." -ForegroundColor Yellow
}

# 6. .env configured for the Web App transport (v3.0)?
$envFile = Join-Path $Root ".env"
if (Test-Path $envFile) {
    $envContent = Get-Content $envFile -Raw
    if ($envContent -match "RAI_WEBAPP_URL=\S+" -and $envContent -match "RAI_AGENT_TOKEN=\S+") {
        Write-Host ".env: RAI_WEBAPP_URL + RAI_AGENT_TOKEN present"
    } elseif ($envContent -match "RAI_SPREADSHEET_ID=\S+") {
        Write-Host ".env: legacy Sheets API mode (works, but migrate to Web App)" -ForegroundColor Yellow
    } else {
        Write-Host ".env: missing RAI_WEBAPP_URL / RAI_AGENT_TOKEN — agent will not start" -ForegroundColor Red
        $ok = $false
    }
} else {
    Write-Host ".env: missing (copy .env.example and fill in)" -ForegroundColor Red
    $ok = $false
}

# 7. Web App reachable? (only when URL is configured; 10s timeout)
if (Test-Path $envFile) {
    $urlMatch = [regex]::Match((Get-Content $envFile -Raw), "RAI_WEBAPP_URL=(\S+)")
    if ($urlMatch.Success) {
        $url = $urlMatch.Groups[1].Value.Trim('"').Trim("'")
        try {
            $resp = Invoke-WebRequest -Uri $url -Method Post -Body '{}' `
                -ContentType "application/json" -TimeoutSec 10 -UseBasicParsing
            # Any JSON reply (even an auth error) proves the Web App is live.
            if ($resp.Content -match "success") {
                Write-Host "Web App: reachable"
            } else {
                Write-Host "Web App: replied but unexpected body" -ForegroundColor Yellow
            }
        } catch {
            Write-Host "Web App: UNREACHABLE ($($_.Exception.Message))" -ForegroundColor Red
            $ok = $false
        }
    }
}

if ($ok) { Write-Host "`nHEALTHY" -ForegroundColor Green; exit 0 }
else { Write-Host "`nPROBLEMS FOUND" -ForegroundColor Red; exit 1 }