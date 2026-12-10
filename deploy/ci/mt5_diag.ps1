# Diagnostics for running MT5 on a GitHub Windows runner (no account, no order):
# session type, terminal processes over time, desktop screenshots, terminal logs.
$out = Join-Path $env:RUNNER_TEMP "diag"
New-Item -ItemType Directory -Force -Path $out | Out-Null
"whoami: $(whoami)"
"session id of this step: $((Get-Process -Id $PID).SessionId)"
try { qwinsta } catch { "qwinsta failed: $_" }
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
function Shot($name) {
    try {
        $b = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
        $bmp = New-Object System.Drawing.Bitmap $b.Width, $b.Height
        $g = [System.Drawing.Graphics]::FromImage($bmp)
        $g.CopyFromScreen($b.Location, [System.Drawing.Point]::Empty, $b.Size)
        $bmp.Save((Join-Path $out "$name.png"))
        "screenshot $name ok ($($b.Width)x$($b.Height))"
    } catch { "screenshot $name failed: $_" }
}
$dir = Split-Path $env:MT5_PATH
Start-Process -FilePath $env:MT5_PATH -ArgumentList "/portable"
foreach ($t in 15, 30, 45, 60, 90, 120, 150) {
    Start-Sleep -Seconds 15
    if ($t -in 30, 90, 150) { Shot "t$t" }
    Get-Process terminal64, liveupdate -ErrorAction SilentlyContinue |
        ForEach-Object { "t=$t s  $($_.ProcessName) pid=$($_.Id) session=$($_.SessionId) start=$($_.StartTime.ToString('HH:mm:ss')) title='$($_.MainWindowTitle)'" }
}
Get-ChildItem $dir -Recurse -Filter *.log -ErrorAction SilentlyContinue | ForEach-Object {
    Copy-Item $_.FullName (Join-Path $out ($_.Directory.Name + "_" + $_.Name))
}
Get-ChildItem "$env:APPDATA\MetaQuotes" -Recurse -Filter *.log -ErrorAction SilentlyContinue | ForEach-Object {
    Copy-Item $_.FullName (Join-Path $out ("appdata_" + $_.Directory.Name + "_" + $_.Name))
}
"files collected:"; Get-ChildItem $out | ForEach-Object { "  $($_.Name) $($_.Length)" }
