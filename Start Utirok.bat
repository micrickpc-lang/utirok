@echo off
chcp 65001 >nul
title Utirok
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File ".\start.ps1"
echo.
echo Utirok stopped. This window can be closed.
pause
