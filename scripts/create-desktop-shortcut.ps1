# Put ONE "SportsAnalyzer" shortcut on the Windows desktop. Run once (again after moving the folder):
#   powershell -ExecutionPolicy Bypass -File scripts\create-desktop-shortcut.ps1
# The shortcut runs start.ps1: it starts everything (Docker, database, updates, API with the automation,
# collector and scraper, dashboard, Stake tab for the helper). Clicked while the app runs, it offers to open the
# dashboard, restart with the newest version, or stop everything, so no separate Stop shortcut is needed.
# Older shortcuts this script made (desktop "Stop SportsAnalyzer", the "Sports Analyser" desktop folder) are
# removed; a folder is only removed when nothing but those shortcuts is in it.
$root = Split-Path $PSScriptRoot -Parent
$desktop = [Environment]::GetFolderPath('Desktop')
$shell = New-Object -ComObject WScript.Shell
$ours = @('SportsAnalyzer.lnk', 'Stop SportsAnalyzer.lnk')

function Ours($path) {
    try { $target = $shell.CreateShortcut($path).TargetPath } catch { return $false }
    return $target -like (Join-Path $root '*SportsAnalyzer.cmd')
}

# Old shortcuts: next to the new one, and in desktop folders holding nothing else.
$old = Join-Path $desktop 'Stop SportsAnalyzer.lnk'
if ((Test-Path $old) -and (Ours $old)) { Remove-Item $old; Write-Host "Removed the old 'Stop SportsAnalyzer' shortcut" }
Get-ChildItem $desktop -Directory | ForEach-Object {
    $items = @(Get-ChildItem $_.FullName -Force)
    if ($items.Count -gt 0 -and -not ($items | Where-Object { $_.Name -notin $ours -or -not (Ours $_.FullName) })) {
        Remove-Item $_.FullName -Recurse
        Write-Host "Removed the old shortcut folder '$($_.Name)'"
    }
}

$link = $shell.CreateShortcut((Join-Path $desktop 'SportsAnalyzer.lnk'))
$link.TargetPath = Join-Path $root 'Start SportsAnalyzer.cmd'
$link.WorkingDirectory = $root
$link.IconLocation = "$env:SystemRoot\System32\imageres.dll,1"
$link.Description = 'Start SportsAnalyzer (everything); click again while it runs to open, restart or stop it'
$link.Save()
Write-Host "Desktop shortcut 'SportsAnalyzer' -> $($link.TargetPath)"
