param(
    [string]$Cargo = "cargo"
)

$ErrorActionPreference = "Stop"
$Repo = Split-Path -Parent $PSScriptRoot
& $Cargo build --manifest-path "$Repo\src-tauri\Cargo.toml" --release
if ($LASTEXITCODE -ne 0) {
    throw "Cargo release build failed with exit code $LASTEXITCODE"
}
Write-Host "Built EXE: $Repo\src-tauri\target\release\kasugai-devin.exe"
