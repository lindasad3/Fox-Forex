# Compiles FoxBridge.mq5 into the terminal's MQL5\Scripts folder (portable
# mode: the data folder is the installation folder).
$ErrorActionPreference = "Stop"
$dir = Split-Path $env:MT5_PATH
$dst = Join-Path $dir "MQL5\Scripts\FoxBridge.mq5"
New-Item -ItemType Directory -Force -Path (Split-Path $dst) | Out-Null
Copy-Item (Join-Path $PSScriptRoot "..\mt5\FoxBridge.mq5") $dst -Force
$log = Join-Path $env:RUNNER_TEMP "compile.log"
$p = Start-Process -FilePath (Join-Path $dir "metaeditor64.exe") -PassThru `
    -ArgumentList "/portable", "/compile:`"$dst`"", "/log:`"$log`""
if (-not $p.WaitForExit(180000)) { throw "MetaEditor did not finish within 3 minutes" }
if (Test-Path $log) { Get-Content $log -Encoding Unicode }
$ex5 = [IO.Path]::ChangeExtension($dst, ".ex5")
if (-not (Test-Path $ex5)) { throw "FoxBridge compilation failed (see log above)" }
Write-Host "FoxBridge compiled: $ex5"
