$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root
$py = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) { throw "Сначала запустите Start Utirok.bat для создания .venv" }
& $py -m pip install --disable-pip-version-check pyinstaller
& $py -m PyInstaller --noconfirm --clean --onefile --windowed --name UtirokAdmin admin_app.py
Write-Host "Готово: dist\UtirokAdmin.exe"
