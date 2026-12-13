@echo off
rem Create a desktop shortcut for DB Query Tool.
rem All user-facing messages are printed by create_shortcut.ps1,
rem so this launcher stays pure ASCII and never garbles on any code page.
chcp 65001 >nul 2>&1
setlocal
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0create_shortcut.ps1"
set "RC=%ERRORLEVEL%"
echo.
if not "%RC%"=="0" (
    echo Shortcut creation FAILED. See the message above.
)
pause
exit /b %RC%
