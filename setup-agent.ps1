#Requires -Version 5.1
<#
.SYNOPSIS
Safely register geminidock-win as a stdio MCP server in Antigravity, Cursor, Claude Desktop, Codex, or custom config.
Automatically detects the absolute python.exe path, backs up existing config (.bak), and preserves all other MCP servers.
Optionally installs the host-side SKILL.md into ~/.agents/skills/geminidock-win/ (never into ~/.gemini/config/skills/).
#>
param(
    [ValidateSet("antigravity", "cursor", "claude", "codex", "all", "print")]
    [string]$Agent = "antigravity",
    [string]$ConfigPath = "",
    [switch]$InstallSkill,
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$McpScript = Join-Path $Root "mcp_server.py"
$SkillSrc = Join-Path $Root "skills\geminidock-win\SKILL.md"
if (-not (Test-Path $McpScript)) {
    throw "mcp_server.py not found at: $McpScript"
}

$PyCmd = Get-Command python -ErrorAction SilentlyContinue
if (-not $PyCmd) {
    $PyCmd = Get-Command py -ErrorAction SilentlyContinue
}
if (-not $PyCmd) {
    throw "Python 3.9+ not found in PATH. Install Python from https://www.python.org/downloads/ first."
}
$PythonExe = $PyCmd.Source

$Entry = [ordered]@{
    command = $PythonExe
    args    = @($McpScript)
}

function Escape-TomlBasicString([string]$Value) {
    return $Value.Replace('\', '\\').Replace('"', '\"')
}

function Build-CodexTomlBlock {
    $pyEsc = Escape-TomlBasicString $PythonExe
    $mcpEsc = Escape-TomlBasicString $McpScript
    return @(
        '[mcp_servers."geminidock-win"]',
        "command = `"$pyEsc`"",
        "args = [`"$mcpEsc`"]"
    ) -join "`n"
}

if ($Agent -eq "print") {
    $snippet = [ordered]@{
        mcpServers = [ordered]@{
            "geminidock-win" = $Entry
        }
    }
    Write-Output "# JSON (Antigravity / Cursor / Claude Desktop)"
    Write-Output ($snippet | ConvertTo-Json -Depth 6)
    Write-Output ""
    Write-Output "# TOML (Codex ~/.codex/config.toml)"
    Write-Output (Build-CodexTomlBlock)
    exit 0
}

function Update-McpJson([string]$TargetPath) {
    $dir = Split-Path -Parent $TargetPath
    if (-not (Test-Path $dir)) {
        if ($DryRun) {
            Write-Host "[DRY-RUN] Would create directory: $dir"
        } else {
            New-Item -ItemType Directory -Force -Path $dir | Out-Null
        }
    }

    $data = [ordered]@{}
    if (Test-Path $TargetPath) {
        $raw = Get-Content -Path $TargetPath -Raw -Encoding UTF8
        if ($raw -and $raw.Trim().Length -gt 0) {
            $parsed = $raw | ConvertFrom-Json
            foreach ($prop in $parsed.PSObject.Properties) {
                $data[$prop.Name] = $prop.Value
            }
        }
    }

    $servers = [ordered]@{}
    if ($data.Contains("mcpServers") -and $null -ne $data["mcpServers"]) {
        foreach ($prop in $data["mcpServers"].PSObject.Properties) {
            $servers[$prop.Name] = $prop.Value
        }
    }
    $servers["geminidock-win"] = $Entry
    $data["mcpServers"] = $servers

    $jsonOut = $data | ConvertTo-Json -Depth 10
    if ($DryRun) {
        Write-Host "[DRY-RUN] Would update JSON: $TargetPath"
        Write-Host $jsonOut
        return
    }

    if (Test-Path $TargetPath) {
        Copy-Item -Path $TargetPath -Destination ($TargetPath + ".bak") -Force
    }
    [System.IO.File]::WriteAllText($TargetPath, $jsonOut + "`n", (New-Object System.Text.UTF8Encoding($false)))
    Write-Host "[OK] Registered geminidock-win in: $TargetPath (backup saved as .bak if existed)"
}

function Update-CodexToml([string]$TargetPath) {
    $dir = Split-Path -Parent $TargetPath
    if (-not (Test-Path $dir)) {
        if ($DryRun) {
            Write-Host "[DRY-RUN] Would create directory: $dir"
        } else {
            New-Item -ItemType Directory -Force -Path $dir | Out-Null
        }
    }

    $block = Build-CodexTomlBlock
    $existing = ""
    if (Test-Path $TargetPath) {
        $existing = Get-Content -Path $TargetPath -Raw -Encoding UTF8
        if ($null -eq $existing) { $existing = "" }
    }

    $normalized = $existing.Replace("`r`n", "`n")
    $lines = if ($normalized.Length -gt 0) { $normalized -split "`n" } else { @() }
    $outLines = New-Object System.Collections.Generic.List[string]
    $inTargetSection = $false
    $replaced = $false

    foreach ($ln in $lines) {
        $trim = $ln.Trim()
        if ($trim -match '^\[mcp_servers\.(?:"geminidock-win"|geminidock-win)\]$') {
            $inTargetSection = $true
            if (-not $replaced) {
                foreach ($bl in ($block -split "`n")) { $outLines.Add($bl) }
                $replaced = $true
            }
            continue
        }
        if ($inTargetSection) {
            if ($trim -match '^\[.+\]$') {
                $inTargetSection = $false
                $outLines.Add($ln)
            }
            continue
        }
        $outLines.Add($ln)
    }

    if (-not $replaced) {
        if ($outLines.Count -gt 0 -and $outLines[$outLines.Count - 1].Trim().Length -gt 0) {
            $outLines.Add("")
        }
        foreach ($bl in ($block -split "`n")) { $outLines.Add($bl) }
    }

    $tomlOut = ($outLines -join "`n").TrimEnd("`n") + "`n"
    if ($DryRun) {
        Write-Host "[DRY-RUN] Would update Codex TOML: $TargetPath"
        Write-Host $tomlOut
        return
    }

    if (Test-Path $TargetPath) {
        Copy-Item -Path $TargetPath -Destination ($TargetPath + ".bak") -Force
    }
    [System.IO.File]::WriteAllText($TargetPath, $tomlOut, (New-Object System.Text.UTF8Encoding($false)))
    Write-Host "[OK] Registered geminidock-win in Codex TOML: $TargetPath (backup saved as .bak if existed)"
}

function Install-HostSkill {
    if (-not (Test-Path $SkillSrc)) {
        Write-Host "[WARN] Skill template not found: $SkillSrc"
        return
    }
    $destDir = Join-Path $env:USERPROFILE ".agents\skills\geminidock-win"
    $destFile = Join-Path $destDir "SKILL.md"
    # Guardrail: never install host dispatch skill into ~/.gemini/config/skills/ (prevents self-dispatch recursion).
    if ($destFile -match '(?i)\\\.gemini\\config\\skills\\') {
        throw "Refused to install host skill into ~/.gemini/config/skills/ to avoid self-dispatch recursion."
    }
    if ($DryRun) {
        Write-Host "[DRY-RUN] Would install host skill to: $destFile"
        return
    }
    New-Item -ItemType Directory -Force -Path $destDir | Out-Null
    Copy-Item -Path $SkillSrc -Destination $destFile -Force
    Write-Host "[OK] Installed host skill: $destFile (intentionally kept outside ~/.gemini/config/skills/)"
}

$Targets = @()
if ($ConfigPath) {
    $kind = if ($ConfigPath.ToLower().EndsWith(".toml") -or $Agent -eq "codex") { "toml" } else { "json" }
    $Targets += [PSCustomObject]@{ Kind = $kind; Path = $ConfigPath }
} else {
    $HomeDir = $env:USERPROFILE
    $AppData = $env:APPDATA
    if ($Agent -eq "antigravity" -or $Agent -eq "all") {
        $Targets += [PSCustomObject]@{ Kind = "json"; Path = (Join-Path $HomeDir ".gemini\config\mcp_config.json") }
    }
    if ($Agent -eq "cursor" -or $Agent -eq "all") {
        $Targets += [PSCustomObject]@{ Kind = "json"; Path = (Join-Path $HomeDir ".cursor\mcp.json") }
    }
    if ($Agent -eq "claude" -or $Agent -eq "all") {
        $Targets += [PSCustomObject]@{ Kind = "json"; Path = (Join-Path $AppData "Claude\claude_desktop_config.json") }
    }
    if ($Agent -eq "codex" -or $Agent -eq "all") {
        $Targets += [PSCustomObject]@{ Kind = "toml"; Path = (Join-Path $HomeDir ".codex\config.toml") }
    }
}

foreach ($t in $Targets) {
    if ($Agent -eq "all" -and -not (Test-Path (Split-Path -Parent $t.Path))) {
        Write-Host "[SKIP] Host config folder not present: $($t.Path)"
        continue
    }
    if ($t.Kind -eq "toml") {
        Update-CodexToml $t.Path
    } else {
        Update-McpJson $t.Path
    }
}

if ($InstallSkill) {
    Install-HostSkill
}

Write-Host "`nDone! Restart your AI host app (Antigravity / Cursor / Claude Desktop / Codex) to load the 'geminidock-win' MCP server."
