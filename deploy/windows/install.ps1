# One-time setup on the Windows PC / VPS that runs the MT5 terminal.
# Run in PowerShell from the repository folder:
#   powershell -ExecutionPolicy Bypass -File deploy\windows\install.ps1
# It installs the Python packages, then runs `check` (places no order).
$repo = (Resolve-Path "$PSScriptRoot\..\..").Path
Set-Location $repo
if (-not (Get-Command py -ErrorAction SilentlyContinue)) {
    Write-Host "Python introuvable. Installez Python 3.12 64 bits depuis python.org, puis relancez ce script."
    exit 1
}
py -3 -c "import struct, sys; print('Python', sys.version.split()[0]); sys.exit(0 if struct.calcsize('P') == 8 else 1)"
if ($LASTEXITCODE -ne 0) { Write-Host "Il faut Python 64 bits (le paquet MetaTrader5 n'existe pas en 32 bits)."; exit 1 }
py -3 -m pip install --upgrade pip
py -3 -m pip install -r requirements-windows.txt
if ($LASTEXITCODE -ne 0) { Write-Host "Installation des paquets echouee (voir ci-dessus)."; exit 1 }
New-Item -ItemType Directory -Force -Path state | Out-Null
Write-Host ""
Write-Host "=== Verification de la connexion MT5 (aucun ordre) ==="
py -3 -m foxforex.cli --config config\mt5_demo.toml check
