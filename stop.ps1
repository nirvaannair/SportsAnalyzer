# Stop the SportsAnalyzer API and dashboard (and any scrape/training they started).
# The database keeps running in Docker; add -Database to stop it too.
# -Everything (the dashboard's Stop button, and [S] in the shortcut's menu): also the log window, a start-up still
# running (so it can't start things again), the database and Docker Desktop. Start again with the SportsAnalyzer
# desktop shortcut. -DelaySeconds: wait this long first (the dashboard gets the API's answer before it stops).
# Ports come from [startup] in config/settings.toml.
param([switch]$Database, [switch]$Everything, [int]$DelaySeconds = 0)
if ($Everything) { $Database = $true }
if ($DelaySeconds -gt 0) { Start-Sleep -Seconds $DelaySeconds }

$root = $PSScriptRoot
Set-Location $root
$python = Join-Path $root '.venv\Scripts\python.exe'
$s = (& $python -c "import json; from backend.core.settings import cfg; print(json.dumps(dict(cfg('startup'), log_spool=cfg('logs.spool_file'))))") | ConvertFrom-Json

# Each step also goes to the app's log (Logs page, salog), through the spool file the API moves into the database.
# Never fatal: a log line must not stop anything.
function Log($level, $message) {
    try {
        if (-not $s -or -not $s.log_spool) { return }
        $line = [ordered]@{ at = (Get-Date).ToString('o'); level = $level; component = 'startup'; message = $message;
                            process = 'stop.ps1'; pid = $PID } | ConvertTo-Json -Compress
        $path = Join-Path $root $s.log_spool
        New-Item -ItemType Directory -Force (Split-Path $path) | Out-Null
        Add-Content -Path $path -Value $line -Encoding utf8
    } catch { }
}
Log 'info' $(if ($Everything) { 'stopping everything: the app, the database and Docker Desktop' } else { 'stopping the API and dashboard' })
Write-Host $(if ($Everything) { 'Stopping SportsAnalyzer, the database and Docker Desktop...' } else { 'Stopping SportsAnalyzer...' })

# A start-up still running (e.g. the log-on task retrying) would start things again: it goes first. Never this
# window itself ([S] in the shortcut's menu runs this script inside start.ps1).
if ($Everything) {
    Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" |
        Where-Object { $_.ProcessId -ne $PID -and $_.CommandLine -and
                       $_.CommandLine.IndexOf((Join-Path $root 'start.ps1'), [StringComparison]::OrdinalIgnoreCase) -ge 0 } |
        ForEach-Object { taskkill /PID $_.ProcessId /T /F *> $null; Log 'info' "stopped a start-up in progress (pid $($_.ProcessId))" }
}

# The PowerShell windows the start script opened go first: they start a stopped server again by themselves
# (startup.restart_after_seconds), so they must not see it stop. /T also ends uvicorn and the dashboard inside them.
Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" |
    Where-Object { $_.CommandLine -match 'SportsAnalyzer (API|dashboard)' } |
    ForEach-Object { taskkill /PID $_.ProcessId /T /F *> $null }
# A port's listener counts as the app only if its command line (or a parent's, up to 3 levels: uvicorn under its
# PowerShell window) names this folder (code review section 7): another program on the port is never taken for the
# app, nor stopped.
function PortOwners($port) {
    @(Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique)
}
function IsOurs($id) {
    $p = Get-CimInstance Win32_Process -Filter "ProcessId=$id" -ErrorAction SilentlyContinue
    for ($i = 0; $p -and $i -le 3; $i++) {
        if ($p.CommandLine -and $p.CommandLine.IndexOf($root, [StringComparison]::OrdinalIgnoreCase) -ge 0) { return $true }
        $p = Get-CimInstance Win32_Process -Filter "ProcessId=$($p.ParentProcessId)" -ErrorAction SilentlyContinue
    }
    $false
}
foreach ($port in $s.api_port, $s.dashboard_port) {
    foreach ($id in PortOwners $port) {
        if (-not (IsOurs $id)) {
            Write-Host "Left the program on port $port alone (pid $id): it isn't SportsAnalyzer"
            Log 'warning' "port $port is held by another program (pid $id): not stopped"
            continue
        }
        taskkill /PID $id /T /F *> $null
        Write-Host "Stopped the process on port $port"
        Log 'info' "stopped the process on port $port (pid $id)"
    }
}
# Anything left: uvicorn's parent process, a scrape, a training or pattern run, a prediction refresh
Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
    Where-Object { $_.CommandLine -match 'backend\.api\.main|backend\.scraping\.run|backend\.training|backend\.patterns|backend\.refresh' } |
    ForEach-Object { taskkill /PID $_.ProcessId /T /F *> $null }

if ($Everything) {  # the log window (salog follow) and its PowerShell window
    Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" |
        Where-Object { $_.CommandLine -and $_.CommandLine.IndexOf((Join-Path $root 'salog.ps1'), [StringComparison]::OrdinalIgnoreCase) -ge 0 } |
        ForEach-Object { taskkill /PID $_.ProcessId /T /F *> $null }
    Get-Process salog -ErrorAction SilentlyContinue | Where-Object { $_.Path -and $_.Path.StartsWith($root, [StringComparison]::OrdinalIgnoreCase) } |
        Stop-Process -Force -ErrorAction SilentlyContinue
    Write-Host "Closed the log window"
}

# The API (and so its database watchdog, which would start Docker again) is gone by now: Docker can stop.
if ($Database) {
    Log 'info' 'stopping the database'
    docker compose stop db
    Write-Host "Stopped the database"
}
if ($Everything) {
    Log 'info' 'stopping Docker Desktop'
    cmd /c "docker desktop stop >nul 2>&1"
    if ($LASTEXITCODE -ne 0) {  # an older Docker Desktop without that command: close its program
        Get-Process 'Docker Desktop' -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
    }
    Write-Host "Stopped Docker Desktop"
}
Log 'info' 'stopped: the app is off'
Write-Host "Done. A running scrape resumes by itself next time (pages are cached)."
if ($Everything) { Write-Host "To start again: double-click the SportsAnalyzer shortcut on your desktop." -ForegroundColor Green }
Start-Sleep -Seconds $s.poll_seconds
