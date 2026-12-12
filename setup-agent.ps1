#Requires -Version 5.1
<#
.SYNOPSIS
Safely register geminidock-win as a stdio MCP server in Antigravity, Cursor, Claude Desktop, or custom config.
Automatically detects the absolute python.exe path, backs up existing config (.bak), and preserves all other MCP servers.
#>
param(
    [ValidateSet("antigravity", "cursor", "claude", "all", "print")]
    [string]$Agent = "antigravity",
    [string]$ConfigPath = "",
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$McpScript = Join-Path $Root "mcp_server.py"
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

if ($Agent -eq "print") {
    $snippet = [ordered]@{
        mcpServers = [ordered]@{
            "geminidock-win" = $Entry
        }
    }
    Write-Output ($snippet | ConvertTo-Json -Depth 6)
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
        Write-Host "[DRY-RUN] Would update: $TargetPath"
        Write-Host $jsonOut
        return
    }

    if (Test-Path $TargetPath) {
        Copy-Item -Path $TargetPath -Destination ($TargetPath + ".bak") -Force
    }
    [System.IO.File]::WriteAllText($TargetPath, $jsonOut + "`n", (New-Object System.Text.UTF8Encoding($false)))
    Write-Host "[OK] Registered geminidock-win in: $TargetPath (backup saved as .bak if existed)"
}

$Targets = @()
if ($ConfigPath) {
    $Targets += $ConfigPath
} else {
    $HomeDir = $env:USERPROFILE
    $AppData = $env:APPDATA
    if ($Agent -eq "antigravity" -or $Agent -eq "all") {
        $Targets += (Join-Path $HomeDir ".gemini\config\mcp_config.json")
    }
    if ($Agent -eq "cursor" -or $Agent -eq "all") {
        $Targets += (Join-Path $HomeDir ".cursor\mcp.json")
    }
    if ($Agent -eq "claude" -or $Agent -eq "all") {
        $Targets += (Join-Path $AppData "Claude\claude_desktop_config.json")
    }
}

foreach ($t in $Targets) {
    if ($Agent -eq "all" -and -not (Test-Path (Split-Path -Parent $t))) {
        Write-Host "[SKIP] Host config folder not present: $t"
        continue
    }
    Update-McpJson $t
}

Write-Host "`nDone! Restart your AI host app (Antigravity / Cursor / Claude Desktop) to load the 'geminidock-win' MCP server."
