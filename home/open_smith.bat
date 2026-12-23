@echo off
setlocal
rem Opens Smith's desktop app (new in 3.0.0; it replaced the browser page). Changes nothing by itself.
set "HOME_DIR=%~dp0"
if "%HOME_DIR:~-1%"=="\" set "HOME_DIR=%HOME_DIR:~0,-1%"
if not exist "%HOME_DIR%\CURRENT" goto notinstalled
set "CUR="
set /p CUR=<"%HOME_DIR%\CURRENT"
if not defined CUR goto notinstalled
set "CODE_DIR=%HOME_DIR%\%CUR%"
set "PYW=%CODE_DIR%\.venv\Scripts\pythonw.exe"
if not exist "%PYW%" goto notinstalled
start "" "%PYW%" "%CODE_DIR%\run_smith.py" app --home "%HOME_DIR%"
exit /b 0
:notinstalled
echo Smith is not installed yet (or was switched off).
pause
exit /b 1
