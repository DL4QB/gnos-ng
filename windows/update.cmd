@echo off
setlocal
cd /d "%~dp0.."
echo ============================================
echo  gnos-ng Update fuer Windows
echo ============================================
echo.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0update.ps1" %*
set RC=%ERRORLEVEL%
echo.
if not "%RC%"=="0" (
    echo Update wurde mit Fehler %RC% beendet.
) else (
    echo Update abgeschlossen.
)
pause
exit /b %RC%
