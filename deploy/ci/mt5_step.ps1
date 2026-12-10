# One agent command on a GitHub Windows runner, in ONE step (GitHub kills a
# step's background processes when the step ends):
#   1. background closer for the terminal's start-up dialogs;
#   2. terminal started logged in (MT5_LOGIN/PASSWORD/SERVER), algo trading on
#      ("/config:" start-up file, deleted as soon as the terminal has read it);
#   3. the agent command (check | run | status | gate), or the probe.
param([string]$Command = "check")
$ErrorActionPreference = "Stop"
$closer = Start-Process python -PassThru -WindowStyle Hidden `
    -RedirectStandardOutput "$env:RUNNER_TEMP\dialogs.log" -RedirectStandardError "$env:RUNNER_TEMP\dialogs.err" `
    -ArgumentList "-u", "$PSScriptRoot\mt5_dialogs.py", "25"
if ($Command -eq "probe") {
    python "$PSScriptRoot\mt5_probe.py"
    exit $LASTEXITCODE
}
if (-not $env:MT5_LOGIN -or -not $env:MT5_PASSWORD -or -not $env:MT5_SERVER) {
    throw "Secrets MT5_LOGIN, MT5_PASSWORD et MT5_SERVER manquants (Settings > Secrets and variables > Actions)"
}
$ini = Join-Path $env:RUNNER_TEMP "mt5start.ini"
@"
[Common]
Login=$($env:MT5_LOGIN)
Password=$($env:MT5_PASSWORD)
Server=$($env:MT5_SERVER)
NewsEnable=0
[Experts]
AllowLiveTrading=1
AllowDllImport=0
Enabled=1
Account=0
Profile=0
"@ | Out-File -FilePath $ini -Encoding ascii
Start-Process -FilePath $env:MT5_PATH -ArgumentList "/config:`"$ini`""
Start-Sleep -Seconds 45
Remove-Item $ini -Force
python -m foxforex.cli --config config/mt5_demo.toml $Command
exit $LASTEXITCODE
