# Build salog (the SportsAnalyzer log viewer) with Rust's cargo. Output: tools\salog\target\release\salog.exe
# Needs Rust once: winget install Rustlang.Rustup   (then open a new PowerShell window)
$ErrorActionPreference = 'Stop'
$cargoBin = Join-Path $env:USERPROFILE '.cargo\bin'
if (-not (Get-Command cargo -ErrorAction SilentlyContinue) -and (Test-Path (Join-Path $cargoBin 'cargo.exe'))) {
    $env:PATH = "$cargoBin;$env:PATH"   # installed, but this window started before the install
}
if (-not (Get-Command cargo -ErrorAction SilentlyContinue)) {
    Write-Host "Rust is not installed. Install it with:  winget install Rustlang.Rustup" -ForegroundColor Red
    exit 1
}
Write-Host "Building salog..." -ForegroundColor Cyan
cargo build --release --quiet --manifest-path (Join-Path $PSScriptRoot 'Cargo.toml')
if ($LASTEXITCODE -ne 0) { Write-Host "The build failed (see above)." -ForegroundColor Red; exit 1 }
Write-Host "Built $(Join-Path $PSScriptRoot 'target\release\salog.exe')" -ForegroundColor Green
