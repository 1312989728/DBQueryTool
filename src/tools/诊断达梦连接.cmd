@echo off
rem Diagnose Dameng (DM) driver files for DB Query Tool.
rem All messages are printed by diagnose_dm.ps1, so this launcher stays pure ASCII.
chcp 65001 >nul 2>&1
setlocal
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0diagnose_dm.ps1"
set "result=%errorlevel%"
echo.
pause
exit /b %result%
