$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location (Split-Path -Parent $root)
$py = Join-Path (Split-Path -Parent $root) ".venv\Scripts\python.exe"
& $py (Join-Path $root "control_server.py")
