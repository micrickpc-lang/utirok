@echo off
chcp 65001 >nul
title Stop Utirok
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File ".\stop.ps1"
echo.
pause
