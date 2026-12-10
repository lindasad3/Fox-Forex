# Installs the MetaTrader 5 terminal on a fresh GitHub Windows runner and
# exports MT5_PATH. A broker-branded installer can be given in MT5_SETUP_URL.
$ErrorActionPreference = "Stop"
# MT5_SETUP_URL may list several links (space separated): the first one that
# downloads is used; MetaQuotes' generic installer is the last resort.
$urls = @(($env:MT5_SETUP_URL -split '\s+') | Where-Object { $_ }) +
        "https://download.mql5.com/cdn/web/metaquotes.software.corp/mt5/mt5setup.exe"
$setup = Join-Path $env:RUNNER_TEMP "mt5setup.exe"
$ok = $false
foreach ($url in $urls) {
    try {
        Invoke-WebRequest -Uri $url -OutFile $setup -UseBasicParsing
        if ((Get-Item $setup).Length -gt 100000) { Write-Host "installer: $url"; $ok = $true; break }
    } catch { Write-Host "installer not available: $url ($($_.Exception.Message))" }
}
if (-not $ok) { throw "no MT5 installer could be downloaded" }
$p = Start-Process -FilePath $setup -ArgumentList "/auto" -PassThru
if (-not $p.WaitForExit(600000)) { throw "MT5 setup did not finish within 10 minutes" }
$term = $null
for ($i = 0; $i -lt 60 -and -not $term; $i++) {
    $term = Get-ChildItem "C:\Program Files", "C:\Program Files (x86)" -Filter terminal64.exe -Recurse -Depth 2 `
        -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $term) { Start-Sleep -Seconds 5 }
}
if (-not $term) { throw "terminal64.exe not found after installation" }
Start-Sleep -Seconds 10
# the installer starts the terminal: stop it, the agent starts its own (logged in)
Get-Process terminal64 -ErrorAction SilentlyContinue | Stop-Process -Force
"MT5_PATH=$($term.FullName)" | Out-File -FilePath $env:GITHUB_ENV -Append -Encoding utf8
Write-Host "MT5 terminal installed: $($term.FullName)"
