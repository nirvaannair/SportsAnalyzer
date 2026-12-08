# Keeps one SportsAnalyzer server running in its window (started by start.ps1; stop.ps1 closes the window first, so a
# stop on purpose stays stopped). Code review S6:
#   - A server that stops by itself is started again after RestartAfter seconds, doubling after each quick crash
#     (one that ran less than QuickSeconds) up to MaxWait, so a server that can't start doesn't restart every 5 s
#     for ever. A run that lasted longer starts the count again.
#   - With -Rollback (the API): after RollbackAfter quick crashes in a row, the code goes back to the last version
#     that started cleanly (GoodFile, written by start.ps1 once the API answered), its packages are installed from
#     requirements.lock, and the crashing version is remembered (BadFile) so start-up doesn't update to it again.
#     Only on a clean checkout of Branch: local work is never touched.
param(
    [Parameter(Mandatory)] [string]$Command,
    [Parameter(Mandatory)] [string]$Name,
    [Parameter(Mandatory)] [string]$Root,
    [int]$RestartAfter = 5,
    [int]$MaxWait = 300,
    [int]$QuickSeconds = 60,
    [int]$RollbackAfter = 3,
    [switch]$Rollback,
    [string]$GoodFile = '',
    [string]$BadFile = '',
    [string]$Branch = 'main',
    [string]$Spool = ''
)

Set-Location $Root

function Log($level, $message) {
    if (-not $Spool) { return }
    try {
        $line = [ordered]@{ at = (Get-Date).ToString('o'); level = $level; component = 'startup'; message = $message;
                            process = 'keep_running.ps1'; pid = $PID } | ConvertTo-Json -Compress
        New-Item -ItemType Directory -Force (Split-Path $Spool) | Out-Null
        Add-Content -Path $Spool -Value $line -Encoding utf8
    } catch { }
}

function Git([string]$arguments) { (cmd /c "git $arguments 2>nul" | Out-String).Trim() }

function TryRollback {
    if (-not $Rollback -or -not $GoodFile -or -not (Test-Path $GoodFile)) { return $false }
    $good = (Get-Content $GoodFile -Raw).Trim()
    $head = Git 'rev-parse HEAD'
    if (-not $good -or $good -eq $head) { return $false }
    if ((Git 'rev-parse --abbrev-ref HEAD') -ne $Branch -or (Git 'status --porcelain --untracked-files=no')) {
        Log 'warning' "$Name keeps crashing; not going back to $($good.Substring(0, 7)): the checkout isn't a clean '$Branch'"
        return $false
    }
    Write-Host "$Name keeps crashing at start-up: going back to the last version that started ($($good.Substring(0, 7)))" -ForegroundColor Yellow
    Log 'error' "$Name crashed $RollbackAfter times in a row at start-up on $($head.Substring(0, 7)): going back to $($good.Substring(0, 7))"
    if ($BadFile) {
        New-Item -ItemType Directory -Force (Split-Path $BadFile) | Out-Null
        Set-Content -Path $BadFile -Value $head -Encoding ascii
    }
    cmd /c "git reset --hard --quiet $good" | Out-Host
    $python = Join-Path $Root '.venv\Scripts\python.exe'
    & $python -m pip install --quiet --disable-pip-version-check --require-hashes -r (Join-Path $Root 'requirements.lock') | Out-Host
    & $python -m pip install --quiet --disable-pip-version-check --no-deps -e $Root | Out-Host
    return $true
}

$quick = 0
while ($true) {
    $started = Get-Date
    Invoke-Expression $Command
    $code = $LASTEXITCODE
    $ran = ((Get-Date) - $started).TotalSeconds
    $quick = if ($ran -lt $QuickSeconds) { $quick + 1 } else { 0 }
    if ($quick -ge $RollbackAfter -and (TryRollback)) { $quick = 0; continue }
    $wait = [Math]::Min($RestartAfter * [Math]::Pow(2, [Math]::Max($quick - 1, 0)), $MaxWait)
    Write-Host "$Name stopped by itself (exit $code after $([int]$ran) s): starting it again in $([int]$wait) s" -ForegroundColor Yellow
    if ($quick -ge 2) { Log 'warning' "$Name stopped by itself $quick times in a row within $QuickSeconds s (exit $code)" }
    Start-Sleep -Seconds $wait
}
