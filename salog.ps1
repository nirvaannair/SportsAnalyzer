# salog: SportsAnalyzer's log in this terminal. Builds the Rust tool first if it's missing or out of date.
#   .\salog.ps1 follow                  everything, live (Ctrl+C to stop)
#   .\salog.ps1 summary                 health: errors per part, automation steps, stalled things
#   .\salog.ps1 errors --since 1d       errors of the last day, with tracebacks
#   .\salog.ps1 -c stake,helper -g timeout --since 2h
#   .\salog.ps1 --help                  every option
# -Window: used by start.ps1 and the Logs page's "Open log window" (titles the window).
param([switch]$Window, [Parameter(ValueFromRemainingArguments = $true)][string[]]$Rest)

$tool = Join-Path $PSScriptRoot 'tools\salog'
$exe = Join-Path $tool 'target\release\salog.exe'
$sources = @(Get-ChildItem (Join-Path $tool 'src') -Recurse -File) + @(Get-Item (Join-Path $tool 'Cargo.toml'))
$newest = ($sources | Measure-Object LastWriteTime -Maximum).Maximum
if (-not (Test-Path $exe) -or (Get-Item $exe).LastWriteTime -lt $newest) {
    & (Join-Path $tool 'build.ps1')
    if ($LASTEXITCODE -ne 0) { exit 1 }
}
if ($Window) { $Rest = @($Rest) + '--window' }
$env:SALOG_ROOT = $PSScriptRoot
& $exe @Rest
exit $LASTEXITCODE
