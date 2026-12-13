@echo off
setlocal EnableDelayedExpansion
chcp 65001 >nul

set "QUAD=%~2"
if "%QUAD%"=="" set "QUAD=TR"

cd /d "%~dp0"
if errorlevel 1 (
    echo [ERRORE] Cartella del bot non trovata: "%~dp0"
    goto :ATTESA_CHIUSURA
)

if not exist "monitor_vinted.py" (
    echo [ERRORE] File monitor_vinted.py non trovato in: %CD%
    goto :ATTESA_CHIUSURA
)

if not exist "vinted_relist.py" (
    echo [ERRORE] File vinted_relist.py non trovato in: %CD%
    goto :ATTESA_CHIUSURA
)

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "Add-Type -AssemblyName System.Windows.Forms; " ^
  "Add-Type -TypeDefinition 'using System; using System.Runtime.InteropServices; public class Win32 { [DllImport(\"kernel32.dll\")] public static extern IntPtr GetConsoleWindow(); [DllImport(\"user32.dll\")] public static extern bool MoveWindow(IntPtr hWnd, int X, int Y, int nWidth, int nHeight, bool bRepaint); }'; " ^
  "$area = [System.Windows.Forms.Screen]::PrimaryScreen.WorkingArea; " ^
  "$w = [int]($area.Width / 2); $h = [int]($area.Height / 2); " ^
  "$q = '%QUAD%'.ToUpper(); " ^
  "$x = $area.X + $w; $y = $area.Y; " ^
  "if ($q -eq 'TL') { $x = $area.X; $y = $area.Y } " ^
  "elseif ($q -eq 'BL') { $x = $area.X; $y = $area.Y + $h } " ^
  "elseif ($q -eq 'BR') { $x = $area.X + $w; $y = $area.Y + $h } " ^
  "$hwnd = [Win32]::GetConsoleWindow(); " ^
  "if ($hwnd -ne [IntPtr]::Zero) { [Win32]::MoveWindow($hwnd, $x, $y, $w, $h, $true) | Out-Null }" >nul 2>nul

echo.
echo ===============================================================
echo                     SELEZIONE BROWSER
echo ===============================================================
set "HAS_EDGE=0"
set "HAS_CHROME=0"
if exist "C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe" set "HAS_EDGE=1"
if exist "C:\Program Files\Microsoft\Edge\Application\msedge.exe" set "HAS_EDGE=1"
where msedge >nul 2>nul && set "HAS_EDGE=1"

if exist "C:\Program Files\Google\Chrome\Application\chrome.exe" set "HAS_CHROME=1"
if exist "C:\Program Files (x86)\Google\Chrome\Application\chrome.exe" set "HAS_CHROME=1"
where chrome >nul 2>nul && set "HAS_CHROME=1"

set "VINTED_BROWSER="
if "%HAS_EDGE%"=="1" if "%HAS_CHROME%"=="1" (
    echo   [1] Microsoft Edge
    echo   [2] Google Chrome
    set /p "SCELTA_B=Scegli browser (1 o 2, INVIO per Edge): "
    if "!SCELTA_B!"=="2" (
        set "VINTED_BROWSER=chrome"
    ) else (
        set "VINTED_BROWSER=edge"
    )
) else if "%HAS_EDGE%"=="1" (
    set "VINTED_BROWSER=edge"
    echo Rilevato Microsoft Edge: selezionato automaticamente.
) else if "%HAS_CHROME%"=="1" (
    set "VINTED_BROWSER=chrome"
    echo Rilevato Google Chrome: selezionato automaticamente.
) else (
    echo [ERRORE] Nessun browser compatibile (Edge o Chrome) trovato su questo PC.
    goto :ATTESA_CHIUSURA
)

echo.
echo ===============================================================
echo                     SELEZIONE PROFILO
echo ===============================================================

set "PROFILO_ARG=%~1"
set "PROFILO="
set "NUM_PROF=0"

if exist "dati_locali\profili" (
    for /f "delims=" %%D in ('dir /b /ad "dati_locali\profili" 2^>nul') do (
        set /a NUM_PROF+=1
        echo   [!NUM_PROF!] Profilo salvato: %%D
        set "PROF_!NUM_PROF!=%%D"
    )
)

set /a IDX_NUOVO=NUM_PROF+1
echo   [%IDX_NUOVO%] Nuovo login (crea un profilo separato senza mischiare dati)

if not "%PROFILO_ARG%"=="" (
    set "PROFILO=%PROFILO_ARG%"
) else if "%NUM_PROF%"=="0" (
    set "SCELTA_P=%IDX_NUOVO%"
) else (
    set /p "SCELTA_P=Scegli opzione (INVIO per profilo salvato [1]): "
    if "!SCELTA_P!"=="" set "SCELTA_P=1"
)

if "%PROFILO%"=="" (
    if "!SCELTA_P!"=="%IDX_NUOVO%" (
        set /p "NOME_NUOVO=Nome nuovo profilo (INVIO per auto con data/ora): "
        if "!NOME_NUOVO!"=="" (
            for /f "tokens=1-4 delims=/.- " %%a in ("%date%") do set "D_TAG=%%a%%b%%c"
            set "T_TAG=%time:~0,2%%time:~3,2%%time:~6,2%"
            set "T_TAG=!T_TAG: =0!"
            set "PROFILO=login_!D_TAG!_!T_TAG!"
        ) else (
            set "PROFILO=!NOME_NUOVO!"
        )
    ) else (
        call set "PROFILO=%%PROF_!SCELTA_P!%%"
        if "!PROFILO!"=="" set "PROFILO=!PROF_1!"
    )
)

set "VINTED_PROFILE=%PROFILO%"
title BOT VINTED [%VINTED_BROWSER%] - %PROFILO%

where py >nul 2>nul
if %errorlevel%==0 (
    py -3 -u "monitor_vinted.py" "%PROFILO%"
) else (
    python -u "monitor_vinted.py" "%PROFILO%"
)
set "EXIT_CODE=%ERRORLEVEL%"

powershell -NoProfile -Command "$procs = Get-CimInstance Win32_Process -Filter \"Name='chrome.exe' OR Name='msedge.exe'\" -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -match 'profili[\\\\/]%PROFILO%' -or $_.CommandLine -match '--user-data-dir=.*%PROFILO%' -or $_.CommandLine -match '9222' }; foreach ($p in $procs) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }" >nul 2>nul

:ATTESA_CHIUSURA
echo.
echo ===============================================================
echo   Esecuzione terminata. Il riepilogo restera' visibile qui.
echo   Chiudi questa finestra (X) quando hai finito di leggere.
echo ===============================================================
:LOOP_ATTESA
timeout /t 3600 /nobreak >nul
goto :LOOP_ATTESA