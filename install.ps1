param(
    [string]$PythonExe = "",
    [string]$EdgeExe = "",
    [int]$CdpPort = 9335
)

$ErrorActionPreference = "Stop"
$pluginRoot = Split-Path -Parent $MyInvocation.MyCommand.Path

if (-not $PythonExe) {
    $candidates = @()
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd -and $cmd.Source -notlike "*WindowsApps*") { $candidates += $cmd.Source }
    $cmd3 = Get-Command python3 -ErrorAction SilentlyContinue
    if ($cmd3 -and $cmd3.Source -notlike "*WindowsApps*") { $candidates += $cmd3.Source }
    foreach ($c in $candidates) {
        & $c -c "import mcp, playwright" 2>$null
        if ($LASTEXITCODE -eq 0) { $PythonExe = $c; break }
    }
}
if (-not $PythonExe) {
    Write-Error "Could not find a Python executable with 'mcp' and 'playwright' installed. Pass -PythonExe <path>."
    exit 1
}

if (-not $EdgeExe) {
    foreach ($p in @(
        "C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        "C:\Program Files\Microsoft\Edge\Application\msedge.exe"
    )) {
        if (Test-Path $p) { $EdgeExe = $p; break }
    }
}
if (-not $EdgeExe) {
    Write-Error "Microsoft Edge not found. Pass -EdgeExe <path>."
    exit 1
}

$profileDir = Join-Path $env:USERPROFILE ".gemini\edge-dual-ai-profile"
$config = @{
    mcpServers = @{
        workbench = @{
            command = $PythonExe
            args = @('${PLUGIN_ROOT}/server/workbench_mcp.py')
            env = @{
                DUAL_AI_EDGE_PATH = $EdgeExe
                DUAL_AI_PROFILE_DIR = $profileDir
                DUAL_AI_CDP_PORT = "$CdpPort"
                DUAL_AI_HEADLESS = "false"
                DUAL_AI_STATE_DIR = '${PLUGIN_DATA}'
            }
        }
    }
}

$json = $config | ConvertTo-Json -Depth 6
[IO.File]::WriteAllText((Join-Path $pluginRoot "mcp_config.json"), $json + "`n", [Text.UTF8Encoding]::new($false))
Write-Host "Updated mcp_config.json with Python=$PythonExe, Edge=$EdgeExe, Port=$CdpPort"
