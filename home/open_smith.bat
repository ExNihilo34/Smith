@echo off
setlocal
rem Opens Smith's own page (dashboard.html) in your browser. Changes nothing outside the Smith folder.
set "HOME_DIR=%~dp0"
if "%HOME_DIR:~-1%"=="\" set "HOME_DIR=%HOME_DIR:~0,-1%"
if not exist "%HOME_DIR%\CURRENT" goto notinstalled
set "CUR="
set /p CUR=<"%HOME_DIR%\CURRENT"
if not defined CUR goto notinstalled
set "CODE_DIR=%HOME_DIR%\%CUR%"
set "PY=%CODE_DIR%\.venv\Scripts\python.exe"
if not exist "%PY%" goto notinstalled
"%PY%" "%CODE_DIR%\run_smith.py" page --home "%HOME_DIR%" >nul
start "" "%HOME_DIR%\dashboard.html"
exit /b 0
:notinstalled
echo Smith is not installed yet (or was switched off).
pause
exit /b 1
