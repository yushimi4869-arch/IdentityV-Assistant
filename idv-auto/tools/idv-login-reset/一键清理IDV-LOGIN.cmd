@echo off
chcp 65001 >nul
setlocal
net session >nul 2>&1
if errorlevel 1 (
    powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0idv-login-reset.ps1"
if errorlevel 1 pause
endlocal
