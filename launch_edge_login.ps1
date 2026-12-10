param(
    [ValidateSet("edge", "chrome")]
    [string]$Browser = $(if ($env:DUAL_AI_BROWSER) { $env:DUAL_AI_BROWSER } else { "edge" }),
    [string]$BrowserPath = "",
    [string]$ProfileDir = "",
    [int]$CdpPort = $(if ($env:DUAL_AI_CDP_PORT) { [int]$env:DUAL_AI_CDP_PORT } else { 9335 })
)

if (-not $BrowserPath) {
    if ($Browser -eq "chrome") {
        $BrowserPath = $env:DUAL_AI_CHROME_PATH
        if (-not $BrowserPath) {
            foreach ($cand in @(
                "C:\Program Files\Google\Chrome\Application\chrome.exe",
                "C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
                (Join-Path $env:LOCALAPPDATA "Google\Chrome\Application\chrome.exe")
            )) {
                if (Test-Path $cand) { $BrowserPath = $cand; break }
            }
        }
    } else {
        $BrowserPath = $env:DUAL_AI_EDGE_PATH
        if (-not $BrowserPath) {
            foreach ($cand in @(
                "C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                "C:\Program Files\Microsoft\Edge\Application\msedge.exe"
            )) {
                if (Test-Path $cand) { $BrowserPath = $cand; break }
            }
        }
    }
}

if (-not $BrowserPath -or -not (Test-Path $BrowserPath)) {
    Write-Error "$Browser executable not found at $BrowserPath. Set DUAL_AI_EDGE_PATH or DUAL_AI_CHROME_PATH."
    exit 1
}

if (-not $ProfileDir) {
    if ($Browser -eq "chrome") {
        $ProfileDir = if ($env:DUAL_AI_CHROME_PROFILE_DIR) { $env:DUAL_AI_CHROME_PROFILE_DIR } else { Join-Path $env:USERPROFILE ".gemini\chrome-dual-ai-profile" }
    } else {
        $ProfileDir = if ($env:DUAL_AI_PROFILE_DIR) { $env:DUAL_AI_PROFILE_DIR } else { Join-Path $env:USERPROFILE ".gemini\edge-dual-ai-profile" }
    }
}
New-Item -ItemType Directory -Force -Path $ProfileDir | Out-Null

$argsList = @(
    "--remote-debugging-port=$CdpPort",
    "--user-data-dir=`"$ProfileDir`"",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-backgrounding-occluded-windows",
    "--disable-renderer-backgrounding",
    "https://gemini.google.com/app",
    "https://chatgpt.com/"
)

Start-Process -FilePath $BrowserPath -ArgumentList $argsList
Write-Host "Launched dedicated $Browser profile ($ProfileDir) on CDP port $CdpPort for Gemini + ChatGPT."
