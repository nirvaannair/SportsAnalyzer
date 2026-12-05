# Stop the SportsAnalyzer API and dashboard (and any scrape/training they started).
# The database keeps running in Docker; add -Database to stop it too.
# Ports come from [startup] in config/settings.toml.
param([switch]$Database)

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
Log 'info' 'stopping the API and dashboard'

# The PowerShell windows the start script opened go first: they start a stopped server again by themselves
# (startup.restart_after_seconds), so they must not see it stop. /T also ends uvicorn and the dashboard inside them.
Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" |
    Where-Object { $_.CommandLine -match 'SportsAnalyzer (API|dashboard)' } |
    ForEach-Object { taskkill /PID $_.ProcessId /T /F *> $null }
foreach ($port in $s.api_port, $s.dashboard_port) {
    $owners = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue |
        Select-Object -ExpandProperty OwningProcess -Unique
    foreach ($id in $owners) {
        taskkill /PID $id /T /F *> $null
        Write-Host "Stopped the process on port $port"
        Log 'info' "stopped the process on port $port (pid $id)"
    }
}
# Anything left: uvicorn's parent process, a scrape or training run
Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
    Where-Object { $_.CommandLine -match 'backend\.api\.main|backend\.scraping\.run|backend\.training' } |
    ForEach-Object { taskkill /PID $_.ProcessId /T /F *> $null }

if ($Database) {
    Log 'info' 'stopping the database'
    docker compose stop db
    Write-Host "Stopped the database"
}
Log 'info' 'stopped: the app is off'
Write-Host "Done. A running scrape resumes by itself next time (pages are cached)."
Start-Sleep -Seconds $s.poll_seconds
