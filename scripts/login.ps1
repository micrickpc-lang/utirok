$ErrorActionPreference = "Stop"
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location -LiteralPath $root
chcp 65001 | Out-Null
$env:PYTHONIOENCODING = "utf-8"

Write-Host "=== Userbot login ===" -ForegroundColor Cyan
Write-Host "Enter the phone number, the code from Telegram and the 2FA password (if enabled)."
Write-Host ""

& .venv\Scripts\python.exe scripts\userbot_login.py
$exitCode = $LASTEXITCODE

Write-Host ""
if ($exitCode -eq 0) {
    Write-Host "Done. Session saved: data\userbot.session" -ForegroundColor Green
} else {
    Write-Host "Script exited with code $exitCode." -ForegroundColor Yellow
}
Read-Host "Press Enter to close"
