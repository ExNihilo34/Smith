@echo off
setlocal
rem Un-pauses Smith and makes sure its Windows tasks are on (the 2-minute look, and the rooms once they are
rem set up), then takes one look.
set "HOME_DIR=%~dp0"
if "%HOME_DIR:~-1%"=="\" set "HOME_DIR=%HOME_DIR:~0,-1%"
if not exist "%HOME_DIR%\CURRENT" goto notinstalled
set "CUR="
set /p CUR=<"%HOME_DIR%\CURRENT"
if not defined CUR goto notinstalled
set "CODE_DIR=%HOME_DIR%\%CUR%"
set "PY=%CODE_DIR%\.venv\Scripts\python.exe"
if not exist "%PY%" goto notinstalled
if exist "%HOME_DIR%\PAUSED" (
  del "%HOME_DIR%\PAUSED"
  echo Smith is no longer paused.
)
powershell -NoProfile -ExecutionPolicy Bypass -File "%HOME_DIR%\schedule_smith.ps1" -HomeDir "%HOME_DIR%" -CodeDir "%CODE_DIR%"
if errorlevel 1 echo The Windows task could not be set. Show this window to Claude.
"%PY%" "%CODE_DIR%\run_smith.py" rooms-ready --home "%HOME_DIR%"
if not errorlevel 1 powershell -NoProfile -ExecutionPolicy Bypass -File "%HOME_DIR%\schedule_smith.ps1" -HomeDir "%HOME_DIR%" -CodeDir "%CODE_DIR%" -Rooms
"%PY%" "%CODE_DIR%\run_smith.py" tick --home "%HOME_DIR%"
"%PY%" "%CODE_DIR%\run_smith.py" status --home "%HOME_DIR%"
pause
exit /b 0
:notinstalled
echo Smith is not installed yet (or was switched off).
echo Double-click _claude_install_smith_v1.1.0.bat first.
pause
exit /b 1
