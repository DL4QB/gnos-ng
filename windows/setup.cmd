@echo off
setlocal
cd /d "%~dp0.."
echo ============================================
echo  gnos-ng Setup fuer Windows
echo ============================================
echo.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup.ps1" %*
set RC=%ERRORLEVEL%
echo.
if not "%RC%"=="0" (
    echo Setup wurde mit Fehler %RC% beendet.
) else (
    echo Setup abgeschlossen.
)
echo.
pause
exit /b %RC%
