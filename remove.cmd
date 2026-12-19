@echo off
setlocal
rem Wichtig: nicht im zu loeschenden Ordner bleiben.
cd /d "%SystemDrive%\"
echo ============================================
echo  gnos-ng und Mercury entfernen
echo ============================================
echo.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0windows\remove.ps1" %*
set RC=%ERRORLEVEL%
if not "%RC%"=="0" (
    echo Entfernen wurde mit Fehler %RC% beendet.
    pause
    exit /b %RC%
)
echo.
echo Die Programmdateien wurden entfernt.
echo Bitte loeschen Sie jetzt diesen Ordner manuell (z. B. im Explorer):
echo   %~dp0
echo.
echo Schliessen Sie danach dieses Fenster, damit der Ordner freigegeben ist.
pause
exit /b 0
