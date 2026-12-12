#Requires -Version 5.1
param(
    [switch]$DryRunTest
)
$ErrorActionPreference = 'Stop'

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Helper = Join-Path $Root "gemini-uia-helper.exe"
$Cli = Join-Path $Root "geminidock_win.py"

Write-Host "=== GeminiDock-Win Doctor ==="
Write-Host "Root   : $Root"
Write-Host "Python : $((Get-Command python).Source)"

if (-not (Test-Path $Helper)) {
    Write-Host "[!] Helper exe missing. Running build.ps1..."
    & (Join-Path $Root "build.ps1")
}

Write-Host "`n[1] Checking Gemini.exe window & Task mode (read-only)..."
& python $Cli check
$checkCode = $LASTEXITCODE
Write-Host "check exit code: $checkCode"

if ($DryRunTest) {
    Write-Host "`n[2] Running zero-submit --dry-run background dispatch test..."
    $tmpTarget = Join-Path $env:TEMP "geminidock-win-doctor-probe"
    New-Item -ItemType Directory -Force -Path $tmpTarget | Out-Null
    try {
        & python $Cli dispatch --dir $tmpTarget --brief "doctor dry-run check" --dry-run
        Write-Host "dry-run exit code: $LASTEXITCODE"
    } finally {
        Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $tmpTarget
    }
}
