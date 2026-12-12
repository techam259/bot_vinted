@echo off
chcp 65001 >nul
title BOT VINTED
cd /d "%~dp0"

if not exist "monitor_vinted.py" (
    echo [ERRORE] File monitor_vinted.py non trovato in: %CD%
    pause
    exit /b 1
)

if not exist "vinted_relist.py" (
    echo [ERRORE] File vinted_relist.py non trovato in: %CD%
    pause
    exit /b 1
)

where py >nul 2>nul
if %errorlevel%==0 (
    py -3 -u monitor_vinted.py
) else (
    python -u monitor_vinted.py
)

set "EXIT_CODE=%ERRORLEVEL%"

powershell -NoProfile -Command "$procs = Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -match '9222' -or $_.CommandLine -match 'dati_locali' }; foreach ($p in $procs) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }" >nul 2>nul

echo.
pause
exit /b %EXIT_CODE%