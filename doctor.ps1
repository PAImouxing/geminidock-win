#Requires -Version 5.1
param(
    [switch]$DryRunTest
)
$ErrorActionPreference = 'Stop'

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Helper = Join-Path $Root "gemini-uia-helper.exe"
$Cli = Join-Path $Root "geminidock_win.py"
$CscExe = Join-Path $env:WINDIR "Microsoft.NET\Framework64\v4.0.30319\csc.exe"

$PassCount = 0
$WarnCount = 0
$FailCount = 0

function Report-Pass([string]$Msg) { $script:PassCount++; Write-Host "[PASS] $Msg" }
function Report-Warn([string]$Msg) { $script:WarnCount++; Write-Host "[WARN] $Msg" }
function Report-Fail([string]$Msg) { $script:FailCount++; Write-Host "[FAIL] $Msg" }

Write-Host "=== GeminiDock-Win Doctor ==="
Write-Host "Root   : $Root"

$pyCmd = Get-Command python -ErrorAction SilentlyContinue
if ($pyCmd) {
    $pyVer = (& $pyCmd.Source --version 2>&1) -join " "
    Report-Pass "Python available: $pyVer ($($pyCmd.Source))"
} else {
    Report-Fail "Python 3.9+ not found in PATH"
}

if (Test-Path $CscExe) {
    Report-Pass ".NET Framework csc.exe available: $CscExe"
} else {
    Report-Warn "csc.exe not found at $CscExe (only needed to recompile win_uia_helper.cs)"
}

if (-not (Test-Path $Helper)) {
    Write-Host "[!] Helper exe missing. Running build.ps1..."
    & (Join-Path $Root "build.ps1")
}
if (Test-Path $Helper) {
    Report-Pass "Native helper binary ready: $Helper"
} else {
    Report-Fail "Helper binary missing after build: $Helper"
}

Write-Host "`n[1] Checking Gemini.exe window, Task mode & health (read-only)..."
$checkRaw = (& python $Cli check 2>&1) -join "`n"
$checkCode = $LASTEXITCODE
Write-Output $checkRaw
Write-Host "check exit code: $checkCode"

$checkObj = $null
try { $checkObj = $checkRaw | ConvertFrom-Json } catch { $checkObj = $null }

if ($checkCode -eq 0 -and $null -ne $checkObj -and $checkObj.ok) {
    Report-Pass "Gemini.exe window accessible (pid=$($checkObj.pid), cloaked=$($checkObj.cloaked))"
    if ($checkObj.is_task_mode) {
        Report-Pass "Task mode active (placeholder=$($checkObj.editor_placeholder))"
    } else {
        Report-Warn "Task mode not confirmed active; switch Gemini.exe to Task mode before dispatching"
    }
    if ($checkObj.in_other_virtual_desktop) {
        Report-Pass "Virtual desktop isolation active (cloaked=$($checkObj.cloaked))"
    } else {
        Report-Warn "Gemini.exe is on the current virtual desktop (recommended: move to Virtual Desktop 2)"
    }
    if ($checkObj.memory_warning) {
        Report-Warn "Gemini.exe memory usage high: $($checkObj.gemini_memory_mb) MB (restart when idle recommended)"
    } else {
        Report-Pass "Gemini.exe memory healthy: $($checkObj.gemini_memory_mb) MB"
    }
    if ($null -ne $checkObj.safety -and $checkObj.safety.cooldown_active) {
        Report-Warn "Safety cooldown active ($($checkObj.safety.safety_state)): $($checkObj.safety.cooldown_reason)"
    } else {
        Report-Pass "Safety state ok (no active cooldown)"
    }
    if ($null -ne $checkObj.helper_health -and $checkObj.helper_health.slow_warning) {
        Report-Warn "Helper latency degraded: $($checkObj.helper_health.reason)"
    } elseif ($null -ne $checkObj.helper_health) {
        Report-Pass "Helper latency healthy (poll_median_ms=$($checkObj.helper_health.poll_median_ms))"
    }
} else {
    Report-Fail "Gemini.exe readiness check failed (exit code $checkCode)"
}

if ($DryRunTest) {
    Write-Host "`n[2] Running zero-submit --dry-run background dispatch test..."
    $tmpTarget = Join-Path $env:TEMP "geminidock-win-doctor-probe"
    New-Item -ItemType Directory -Force -Path $tmpTarget | Out-Null
    try {
        $dryRaw = (& python $Cli dispatch --dir $tmpTarget --brief "doctor dry-run check" --dry-run 2>&1) -join "`n"
        $dryCode = $LASTEXITCODE
        Write-Output $dryRaw
        Write-Host "dry-run exit code: $dryCode"
        $dryObj = $null
        try { $dryObj = $dryRaw | ConvertFrom-Json } catch { $dryObj = $null }
        if ($dryCode -eq 0 -and $null -ne $dryObj -and $dryObj.ok -and $dryObj.helper.foreground_unchanged) {
            Report-Pass "Zero-focus-steal dry-run succeeded (foreground_unchanged=true, dispatch_ms=$($dryObj.helper.dispatch_ms))"
        } else {
            Report-Fail "Dry-run test failed or foreground changed (exit code $dryCode)"
        }
    } finally {
        Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $tmpTarget
    }
}

Write-Host "`nDoctor Summary: PASS=$PassCount WARN=$WarnCount FAIL=$FailCount"
if ($FailCount -gt 0) {
    exit 1
}
exit 0
