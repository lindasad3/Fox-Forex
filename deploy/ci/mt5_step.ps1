# One agent command on a GitHub Windows runner, in ONE step (GitHub kills a
# step's background processes when the step ends):
#   1. background closer for the terminal's start-up dialogs;
#   2. terminal started in portable mode, logged in when MT5_LOGIN/PASSWORD/
#      SERVER are given, algo trading on, FoxBridge script started on a chart
#      ("/config:" start-up file, deleted once the terminal has read it).
#      MT5 only runs a script once its chart's symbol exists, and brokers name
#      symbols differently (EURUSD.pro at OANDA TMS): candidate names are
#      tried in turn until the bridge answers;
#   3. the agent command (check | run | status | gate) or the probe, talking
#      to the terminal through FoxBridge's files.
param([string]$Command = "check")
$ErrorActionPreference = "Stop"
$env:FOXFOREX_MT5_TRANSPORT = "files"
$env:PYTHONPATH = (Resolve-Path "$PSScriptRoot\..\..").Path
Start-Process python -WindowStyle Hidden `
    -RedirectStandardOutput "$env:RUNNER_TEMP\dialogs.log" -RedirectStandardError "$env:RUNNER_TEMP\dialogs.err" `
    -ArgumentList "-u", "$PSScriptRoot\mt5_dialogs.py", "25" | Out-Null
$login = ""
if ($env:MT5_LOGIN -and $env:MT5_PASSWORD -and $env:MT5_SERVER) {
    $login = "Login=$($env:MT5_LOGIN)`r`nPassword=$($env:MT5_PASSWORD)`r`nServer=$($env:MT5_SERVER)`r`n"
} elseif ($Command -ne "probe") {
    throw "Secrets MT5_LOGIN, MT5_PASSWORD et MT5_SERVER manquants (Settings > Secrets and variables > Actions)"
}
$symbols = @(($env:MT5_START_SYMBOLS -split '\s+') | Where-Object { $_ })
if (-not $symbols) { $symbols = @("EURUSD.pro", "EURUSD", "EURUSD-g", "EURUSDm", "EURUSD.r") }
$ini = Join-Path $env:RUNNER_TEMP "mt5start.ini"
$up = $false
foreach ($sym in $symbols) {
    "[Common]`r`n$($login)NewsEnable=0`r`n[Experts]`r`nAllowLiveTrading=1`r`nAllowDllImport=0`r`nEnabled=1`r`n" +
    "Account=0`r`nProfile=0`r`n[StartUp]`r`nScript=FoxBridge`r`nSymbol=$sym`r`nPeriod=H1`r`n" |
        Out-File -FilePath $ini -Encoding ascii -NoNewline
    Write-Host "starting the terminal, FoxBridge on $sym"
    Start-Process -FilePath $env:MT5_PATH -ArgumentList "/portable", "/config:`"$ini`""
    Start-Sleep -Seconds 15
    Remove-Item $ini -Force
    python -c "import sys; from foxforex.broker.mt5_bridge import FileBridgeMT5 as B; sys.exit(0 if B(start_timeout=90).initialize() else 1)"
    if ($LASTEXITCODE -eq 0) { Write-Host "FoxBridge answers (chart $sym)"; $up = $true; break }
    Write-Host "no answer with $sym"
    Get-Process terminal64 -ErrorAction SilentlyContinue | Stop-Process -Force
    Start-Sleep -Seconds 5
}
if (-not $up) {
    Write-Host "FoxBridge never answered: none of the symbols $($symbols -join ', ') exists on this server, or login failed"
    & "$PSScriptRoot\mt5_diag.ps1"
    exit 1
}
if ($Command -eq "probe") {
    python "$PSScriptRoot\mt5_probe.py"
} else {
    python -m foxforex.cli --config config/mt5_demo.toml $Command
}
$code = $LASTEXITCODE
if ($code -ne 0 -or $Command -eq "probe") {
    # while the terminal is still alive (GitHub stops it with this step)
    & "$PSScriptRoot\mt5_diag.ps1"
}
exit $code
