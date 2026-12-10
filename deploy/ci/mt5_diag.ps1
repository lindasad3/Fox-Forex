# Collects what is needed to understand an MT5 failure on a GitHub runner:
# a desktop screenshot, the terminal logs, the dialog-closer log.
$out = Join-Path $env:RUNNER_TEMP "diag"
New-Item -ItemType Directory -Force -Path $out | Out-Null
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
try {
    $b = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
    $bmp = New-Object System.Drawing.Bitmap $b.Width, $b.Height
    [System.Drawing.Graphics]::FromImage($bmp).CopyFromScreen($b.Location, [System.Drawing.Point]::Empty, $b.Size)
    $bmp.Save((Join-Path $out "screen.png"))
} catch { "screenshot failed: $_" }
"terminal processes:"; Get-Process terminal64 -ErrorAction SilentlyContinue | ForEach-Object { "  pid=$($_.Id) title='$($_.MainWindowTitle)'" }
"bridge folder:"; Get-ChildItem "$env:APPDATA\MetaQuotes\Terminal\Common\Files\FoxBridge" -ErrorAction SilentlyContinue | ForEach-Object { "  $($_.Name)" }
$logs = @(Get-ChildItem (Split-Path $env:MT5_PATH), "$env:APPDATA\MetaQuotes" -Recurse -Filter *.log -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -ne "metaeditor.log" -and $_.Directory.Name -eq "logs" })
foreach ($l in $logs) {
    "===== $($l.FullName)"
    Get-Content $l.FullName -Encoding Unicode | Select-Object -Last 40
    Copy-Item $l.FullName (Join-Path $out ($l.Directory.Parent.Name + "_" + $l.Name))
}
$d = Join-Path $env:RUNNER_TEMP "dialogs.log"
if (Test-Path $d) { "===== dialog closer"; Get-Content $d; Copy-Item $d $out }
$e = Join-Path $env:RUNNER_TEMP "dialogs.err"
if ((Test-Path $e) -and (Get-Item $e).Length) { "===== dialog closer errors"; Get-Content $e; Copy-Item $e $out }
