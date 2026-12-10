# Starts the terminal logged in to the account given in MT5_LOGIN /
# MT5_PASSWORD / MT5_SERVER, with algorithmic trading allowed (documented
# "/config:" start-up file). The file holding the password is deleted once
# the terminal has read it.
$ErrorActionPreference = "Stop"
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
Start-Sleep -Seconds 30
Remove-Item $ini -Force
Write-Host "MT5 terminal started"
