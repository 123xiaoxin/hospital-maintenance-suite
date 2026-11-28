@echo off
setlocal
echo Copy one existing completed LOCAL evidence file into a new folder.
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0collector.ps1"
set "RESULT=%ERRORLEVEL%"
echo.
pause
exit /b %RESULT%
endlocal
