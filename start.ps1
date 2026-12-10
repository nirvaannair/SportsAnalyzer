# Start everything SportsAnalyzer needs, then open the dashboard.
#   Double-click the desktop shortcut "SportsAnalyzer" (or "Start SportsAnalyzer.cmd") to run this.
# On a fresh start it first updates to the newest version (git, clean main checkout only) and reinstalls
# packages whose lists changed. If the app is already running, it asks: open the dashboard, restart with the
# newest version, or stop everything - so one shortcut does it all.
# Waits, ports and switches come from [startup] in config/settings.toml.
# -Unattended (used by the log-on task): no prompts, longer Docker wait, retries, log in data/logs.
# -NoMenu: if already running, just open the dashboard (no question).
param([switch]$Unattended, [int]$Attempt = 1, [switch]$NoMenu)

$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$venv = Join-Path $root '.venv\Scripts'
Set-Location $root

function Step($text) { $script:step = $text; Write-Host "`n> $text" -ForegroundColor Cyan }
function Done($text) { Write-Host "  $text" -ForegroundColor Green; Log 'info' "$($script:step): $text" }
# Each step also goes to the app's log (Logs page, salog), through the spool file the API moves into the database.
# Never fatal: a log line must not stop anything.
function Log($level, $message) {
    try {
        if (-not $s -or -not $s.log_spool) { return }
        $line = [ordered]@{ at = (Get-Date).ToString('o'); level = $level; component = 'startup'; message = $message;
                            process = 'start.ps1'; pid = $PID } | ConvertTo-Json -Compress
        $path = Join-Path $root $s.log_spool
        New-Item -ItemType Directory -Force (Split-Path $path) | Out-Null
        Add-Content -Path $path -Value $line -Encoding utf8
    } catch { }
}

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
function Listening($port) { [bool](PortOwners $port | Where-Object { IsOurs $_ } | Select-Object -First 1) }
function Foreign($port) {
    $other = PortOwners $port | Where-Object { -not (IsOurs $_) } | Select-Object -First 1
    if ($other) { $name = (Get-Process -Id $other -ErrorAction SilentlyContinue).ProcessName; "$name, pid $other" }
}
function EndLog { if ($Unattended) { try { Stop-Transcript | Out-Null } catch {} } }
function Fail($text) {
    Write-Host "`n  $text" -ForegroundColor Red
    Log 'error' "$($script:step): $text"
    if ($Unattended) {
        if ($s -and $Attempt -lt $s.autostart_attempts) {
            Write-Host "  Trying again in $($s.autostart_retry_seconds) seconds (attempt $($Attempt + 1) of $($s.autostart_attempts))..."
            Start-Sleep -Seconds $s.autostart_retry_seconds
            EndLog
            & $PSCommandPath -Unattended -Attempt ($Attempt + 1)
            exit $LASTEXITCODE
        }
        EndLog
        exit 1
    }
    Read-Host "`nPress Enter to close"
    exit 1
}
# Any other error also goes through Fail, so the log-on task logs it and tries again instead of just closing.
trap { Fail "Unexpected error: $_" }

# Programs (docker, alembic, npm, taskkill) run through these helpers, and only their exit code decides
# what happens next. Windows PowerShell 5.1, which the log-on task uses, stops the whole script when a
# program's error output is redirected while $ErrorActionPreference is 'Stop' - e.g. `docker info` while
# Docker Desktop is still starting. Both return $true when the program worked.
function Quiet([string]$command) { cmd /c "$command >nul 2>&1"; $LASTEXITCODE -eq 0 }   # prints nothing
function Run([scriptblock]$command) {                                                     # shows its output
    $ErrorActionPreference = 'Continue'
    try { & $command | Out-Host } catch { Write-Host "  $_" -ForegroundColor Red; return $false }
    $LASTEXITCODE -eq 0
}

Write-Host "SportsAnalyzer start-up" -ForegroundColor White

# 0. One-time setup checks
if (-not (Test-Path (Join-Path $venv 'python.exe'))) { Fail "No Python environment (.venv) here. See README > Easy guide > One-time setup." }
if (-not (Test-Path (Join-Path $root '.env'))) { Fail "No .env file here. Copy .env.example to .env and fill it in." }
if (-not (Test-Path (Join-Path $root 'frontend\node_modules'))) {
    Step "Installing dashboard packages (first run only)"
    if (-not (Run { npm.cmd --prefix frontend ci })) { Fail "Installing the dashboard packages failed (see above)." }
}

# Settings (single source: config/settings.toml + your Settings-page changes)
function ReadSettings {
    $json = & (Join-Path $venv 'python.exe') -c "import json; from backend.core.settings import cfg; print(json.dumps(dict(cfg('startup'), log_spool=cfg('logs.spool_file'), log_window=cfg('logs.window'))))"
    if ($LASTEXITCODE -ne 0) { Fail "Could not read config/settings.toml (see the error above)." }
    return ($json | ConvertFrom-Json)
}
$s = ReadSettings
Log 'info' "start-up begins$(if ($Unattended) { " (unattended, attempt $Attempt)" })"
$apiPort = [int]$s.api_port
$webPort = [int]$s.dashboard_port
$dockerWait = if ($Unattended) { $s.autostart_docker_wait_seconds } else { $s.docker_wait_seconds }
if ($Unattended) {
    $log = Join-Path $root $s.autostart_log
    New-Item -ItemType Directory -Force (Split-Path $log) | Out-Null
    Start-Transcript -Path $log -Append | Out-Null
    Write-Host "Log-on start, attempt $Attempt of $($s.autostart_attempts), $(Get-Date)"
}

function WaitFor([scriptblock]$ready, [int]$seconds) {
    $deadline = (Get-Date).AddSeconds($seconds)
    while (-not (& $ready) -and (Get-Date) -lt $deadline) { Start-Sleep -Seconds $s.poll_seconds }
    return (& $ready)
}

# The app's own answers (status of the Stake helper, training runs); $null when the API doesn't answer.
function Api($path) {
    try { Invoke-RestMethod -UseBasicParsing -TimeoutSec 10 "http://127.0.0.1:$apiPort$path" } catch { $null }
}

# A key press within $seconds (upper case), or '' when the time runs out.
function ReadKey([int]$seconds) {
    $deadline = (Get-Date).AddSeconds($seconds)
    try {
        while ((Get-Date) -lt $deadline) {
            if ([Console]::KeyAvailable) { return ([string][Console]::ReadKey($true).KeyChar).ToUpper() }
            Start-Sleep -Milliseconds 200
        }
    } catch { }  # no console to read keys from (started by another program): take the default
    return ''
}

# Newest version from GitHub: fast-forward only, and only on a clean checkout of the update branch, so local
# work is never touched. Never fatal: without a network the app starts as it is.
function UpdateCode {
    Step "Updating to the newest version"
    if (-not $s.update_on_start) { Done "switched off (startup.update_on_start)"; return }
    if (-not (Quiet 'git --version')) { Done "git not found: starting the version that is here"; return }
    $branch = (cmd /c "git rev-parse --abbrev-ref HEAD 2>nul" | Out-String).Trim()
    $dirty = (cmd /c "git status --porcelain --untracked-files=no 2>nul" | Out-String).Trim()
    if ($branch -ne $s.update_branch) { Done "on branch '$branch', not '$($s.update_branch)': not updating"; return }
    if ($dirty) { Done "files changed by hand here: not updating (commit or undo them first)"; return }
    $before = (cmd /c "git rev-parse HEAD 2>nul" | Out-String).Trim()
    if (-not (Run { git fetch --quiet origin $s.update_branch })) {
        Write-Host "  Could not update (no network?). Starting the version that is here." -ForegroundColor Yellow
        return
    }
    # A version the API kept crashing on was rolled back (scripts/keep_running.ps1): not updated to again (S6).
    $remote = (cmd /c "git rev-parse FETCH_HEAD 2>nul" | Out-String).Trim()
    $badFile = Join-Path (Join-Path $root $s.stamp_dir) 'bad_commit'
    if ((Test-Path $badFile) -and $remote -eq (Get-Content $badFile -Raw).Trim()) {
        Done "the newest version ($($remote.Substring(0, 7))) crashed at start-up before: staying on $($before.Substring(0, 7))"
        return
    }
    if (-not (Run { git merge --ff-only --quiet FETCH_HEAD })) {
        Write-Host "  Could not update (not a fast-forward). Starting the version that is here." -ForegroundColor Yellow
        return
    }
    $after = (cmd /c "git rev-parse HEAD 2>nul" | Out-String).Trim()
    if ($before -eq $after) { Done "already the newest" } else { Done "updated $($before.Substring(0, 7)) -> $($after.Substring(0, 7))" }
}

# Reinstall packages when their list changed since the last start (after an update). Stamps live in
# startup.stamp_dir; with no stamp yet, the packages are (re)installed once.
function Stamp($name) { Join-Path (Join-Path $root $s.stamp_dir) "$name.sha256" }
function Changed($file, $name) {
    $hash = (Get-FileHash (Join-Path $root $file) -Algorithm SHA256).Hash
    $old = if (Test-Path (Stamp $name)) { (Get-Content (Stamp $name) -Raw).Trim() } else { '' }
    return @{ changed = ($hash -ne $old); hash = $hash }
}
function SaveStamp($name, $hash) {
    New-Item -ItemType Directory -Force (Split-Path (Stamp $name)) | Out-Null
    Set-Content -Path (Stamp $name) -Value $hash -Encoding ascii
}
function UpdatePackages {
    Step "Packages"
    # Exactly the versions in requirements.lock, each checked against its hash (code review S6): an update can't pull
    # in a new major version or a tampered package. The app itself is then installed without touching any package.
    $py = Changed 'requirements.lock' 'python'
    if ($py.changed) {
        Write-Host "  Python package list changed: installing..."
        $pip = Join-Path $venv 'python.exe'
        if (-not (Run { & $pip -m pip install --quiet --disable-pip-version-check --require-hashes -r (Join-Path $root 'requirements.lock') })) {
            Fail "Installing the Python packages failed (see above)."
        }
        if (-not (Run { & $pip -m pip install --quiet --disable-pip-version-check --no-deps -e $root })) {
            Fail "Installing the app failed (see above)."
        }
        SaveStamp 'python' $py.hash
    }
    $web = Changed 'frontend\package-lock.json' 'dashboard'
    if ($web.changed -and -not (Listening $webPort)) {
        Write-Host "  Dashboard package list changed: installing..."
        if (-not (Run { npm.cmd --prefix frontend ci --no-audit --no-fund })) { Fail "Installing the dashboard packages failed (see above)." }
        SaveStamp 'dashboard' $web.hash
    }
    Done "up to date"
}

# A server that stops by itself (crash) is started again in its window by scripts/keep_running.ps1: after
# startup.restart_after_seconds, doubling after each quick crash up to restart_max_seconds; the API goes back to the
# last version that started cleanly after rollback_after_crashes quick crashes (code review S6). stop.ps1 closes the
# windows first, so a stop on purpose stays stopped.
function KeepRunning($command, $name, [switch]$rollback) {
    $script = Join-Path $root 'scripts\keep_running.ps1'
    $stamps = Join-Path $root $s.stamp_dir
    $quoted = $command -replace "'", "''"
    "& '$script' -Command '$quoted' -Name '$name' -Root '$root' -RestartAfter $($s.restart_after_seconds) " +
        "-MaxWait $($s.restart_max_seconds) -QuickSeconds $($s.quick_crash_seconds) -RollbackAfter $($s.rollback_after_crashes) " +
        "-GoodFile '$(Join-Path $stamps 'good_commit')' -BadFile '$(Join-Path $stamps 'bad_commit')' " +
        "-Branch '$($s.update_branch)' -Spool '$(Join-Path $root $s.log_spool)'" + $(if ($rollback) { ' -Rollback' } else { '' })
}

function StartDashboard($style) {
    $web = "`$host.UI.RawUI.WindowTitle = 'SportsAnalyzer dashboard'; Set-Location '$root'; `$env:SA_DASHBOARD_PORT = '$webPort'; `$env:SA_API_PORT = '$apiPort'; " + (KeepRunning 'npm.cmd --prefix frontend run dev' 'The dashboard')
    # npm.cmd, not npm: Windows PowerShell may refuse the unsigned npm.ps1 (execution policy AllSigned).
    Start-Process powershell -ArgumentList '-NoProfile', '-ExecutionPolicy', 'Bypass', '-NoExit', '-Command', $web -WindowStyle $style
}

# Already running? One shortcut does it all: open, restart with the newest version, or stop.
if ((Listening $apiPort) -and -not $Unattended -and -not $NoMenu) {
    Step "SportsAnalyzer is already running"
    $active = @(Api '/api/training/runs?limit=5') | Where-Object { $_ -and $_.status -in @('running', 'queued') }
    if ($active) {
        Write-Host "  Training run #$($active[0].id) is in progress: restarting or stopping now ends it (it is started again later by itself)." -ForegroundColor Yellow
    }
    Write-Host "  [Enter] open the dashboard   [R] restart with the newest version   [S] stop everything (with Docker)"
    Write-Host "  (opens the dashboard by itself after $($s.menu_seconds) seconds)" -ForegroundColor DarkGray
    $key = ReadKey $s.menu_seconds
    if ($key -eq 'S') {
        & (Join-Path $root 'stop.ps1') -Everything  # the app, the database and Docker Desktop
        exit 0
    }
    if ($key -ne 'R') {
        Start-Process "http://localhost:$webPort"
        Done "dashboard opened"
        exit 0
    }
    & (Join-Path $root 'stop.ps1')
}

# 0b. Fresh start: newest version and its packages first (a running app keeps the version it started with)
if (-not (Listening $apiPort)) {
    UpdateCode
    $s = ReadSettings  # the update may have changed settings
    UpdatePackages
}

# 1. Docker Desktop (runs the database)
Step "Docker Desktop"
if (-not (Quiet 'docker info')) {
    $docker = Join-Path $env:ProgramFiles 'Docker\Docker\Docker Desktop.exe'
    if (-not (Test-Path $docker)) { Fail "Docker Desktop is not installed." }
    Start-Process $docker
    Write-Host "  Starting Docker Desktop (this can take a minute)..."
    $up = WaitFor { Quiet 'docker info' } $dockerWait
    if (-not $up) { Fail "Docker Desktop did not start. Open it by hand, then run this again." }
}
Done "running"

# 2. Database
Step "Database (Postgres in Docker)"
if (-not (Run { docker compose up -d --wait db })) { Fail "The database container did not start. Check Docker Desktop." }
Done "running"

# 3. Database migrations (adds any new tables)
Step "Database migrations"
if (-not (Run { & (Join-Path $venv 'alembic.exe') upgrade heads })) { Fail "Migrations failed (see above)." }
Done "up to date"

# 4. API server (also runs automation, the collector and the always-on scraper)
Step "API server"
if (Listening $apiPort) {
    Done "already running on port $apiPort"
} elseif ($other = Foreign $apiPort) {
    Fail "Port $apiPort is used by another program ($other). Close it, or change startup.api_port in config/settings.toml."
} else {
    $api = "`$host.UI.RawUI.WindowTitle = 'SportsAnalyzer API'; Set-Location '$root'; " + (KeepRunning "& '$venv\uvicorn.exe' backend.api.main:app --port $apiPort" 'The API' -rollback)
    Start-Process powershell -ArgumentList '-NoProfile', '-ExecutionPolicy', 'Bypass', '-NoExit', '-Command', $api -WindowStyle Minimized
    Done "starting (minimised window 'SportsAnalyzer API')"
}

# 5. Dashboard
Step "Dashboard"
if (Listening $webPort) {
    Done "already running on port $webPort"
} elseif ($other = Foreign $webPort) {
    Fail "Port $webPort is used by another program ($other). Close it, or change startup.dashboard_port in config/settings.toml."
} else {
    StartDashboard 'Minimized'
    Done "starting (minimised window 'SportsAnalyzer dashboard')"
}

# 6. Wait until both answer (retry the dashboard in a visible window if needed), then open the browser
Step "Waiting for everything to answer"
if (-not (WaitFor { Listening $apiPort } $s.services_wait_seconds)) {
    Fail "The API did not start. Open the 'SportsAnalyzer API' window to see why."
}
# The version that started cleanly: the API's window goes back to it if a later version keeps crashing (S6).
if (WaitFor { [bool](Api '/api/health') } $s.services_wait_seconds) {
    $good = Join-Path (Join-Path $root $s.stamp_dir) 'good_commit'
    New-Item -ItemType Directory -Force (Split-Path $good) | Out-Null
    Set-Content -Path $good -Value (cmd /c "git rev-parse HEAD 2>nul" | Out-String).Trim() -Encoding ascii
}
$tries = 0
while (-not (WaitFor { Listening $webPort } $s.services_wait_seconds)) {
    if ($tries -ge $s.dashboard_retries) { Fail "The dashboard did not start. Look at the 'SportsAnalyzer dashboard' window for the error." }
    $tries++
    Write-Host "  The dashboard didn't answer; starting it again in a visible window..." -ForegroundColor Yellow
    Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" |
        Where-Object { $_.CommandLine -match 'SportsAnalyzer dashboard' } |
        ForEach-Object { $null = Quiet "taskkill /PID $($_.ProcessId) /T /F" }
    StartDashboard 'Normal'
}
Done "ready"

Start-Process "http://localhost:$webPort"

# 7. Stake: the helper (Chrome extension) needs a logged-in stake.com tab in Chrome. Give an open tab time to
# check in (Chrome runs background timers about once a minute); if none does, open Stake in Chrome.
Step "Stake helper"
if (-not $s.open_stake) {
    Done "not checked (startup.open_stake is off)"
} else {
    $connected = WaitFor { $status = Api '/api/stake/status'; [bool]($status -and $status.helper.connected) } $s.helper_wait_seconds
    if ($connected) {
        Done "connected"
    } else {
        $chrome = @(
            (Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe' -ErrorAction SilentlyContinue).'(default)',
            (Get-ItemProperty 'HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe' -ErrorAction SilentlyContinue).'(default)',
            (Join-Path $env:ProgramFiles 'Google\Chrome\Application\chrome.exe'),
            (Join-Path ${env:ProgramFiles(x86)} 'Google\Chrome\Application\chrome.exe'),
            (Join-Path $env:LOCALAPPDATA 'Google\Chrome\Application\chrome.exe')
        ) | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
        if ($chrome) {
            Start-Process $chrome $s.stake_url
            Done "not connected yet: opened Stake in Chrome (log in there if asked; the helper connects within a minute)"
        } else {
            Write-Host "  Chrome not found: open stake.com in Chrome with the SportsAnalyzer Stake Helper extension." -ForegroundColor Yellow
        }
    }
}

# 8. The log window: every event from every part of the app, live, in its own console window (salog follow)
Step "Log window"
if (-not $s.open_log_window) {
    Done "not opened (startup.open_log_window is off)"
} elseif (Get-Process salog -ErrorAction SilentlyContinue) {
    Done "already open"
} else {
    $view = @(-split $s.log_window.command)
    Start-Process powershell -ArgumentList (@('-NoLogo', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-NoExit', '-File',
        (Join-Path $root 'salog.ps1'), '-Window') + $view)
    Done "opened '$($s.log_window.title)' (first time: it builds the log tool, about a minute)"
}

Log 'info' 'start-up finished: all running'
Write-Host "`nAll running. The dashboard is open in your browser." -ForegroundColor Green
Write-Host "To stop or restart: double-click the SportsAnalyzer shortcut again."
EndLog
Start-Sleep -Seconds $s.close_after_seconds
