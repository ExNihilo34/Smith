@echo off
setlocal
rem Smith 1.1.0: puts Smith in #break_room and #meeting_room as a full member.
rem You paste Smith's own Discord bot token and its own Anthropic key (both hidden; they go into Windows
rem Credential Manager, never into a file). Smith finds the rooms, you and the other agents by itself and
rem shows you what it found before anything is saved. Safe to run again (for example with a new key).
set "HOME_DIR=%~dp0"
if "%HOME_DIR:~-1%"=="\" set "HOME_DIR=%HOME_DIR:~0,-1%"
if not exist "%HOME_DIR%\CURRENT" goto notinstalled
set "CUR="
set /p CUR=<"%HOME_DIR%\CURRENT"
if not defined CUR goto notinstalled
set "CODE_DIR=%HOME_DIR%\%CUR%"
set "PY=%CODE_DIR%\.venv\Scripts\python.exe"
if not exist "%PY%" goto notinstalled
if not exist "%CODE_DIR%\smith\rooms.py" (
  echo The Smith version in use ^(%CUR%^) has no rooms yet. Run _claude_install_smith_v1.1.0.bat first.
  pause
  exit /b 1
)
"%PY%" "%CODE_DIR%\run_smith.py" setup-rooms --home "%HOME_DIR%"
if errorlevel 1 (
  echo.
  echo Smith's rooms were NOT set up. Nothing was switched on.
  pause
  exit /b 1
)
echo.
echo Starting Smith in the rooms...
powershell -NoProfile -ExecutionPolicy Bypass -File "%HOME_DIR%\schedule_smith.ps1" -HomeDir "%HOME_DIR%" -CodeDir "%CODE_DIR%" -Rooms
if errorlevel 1 (
  echo The "Smith Rooms" Windows task could not be added. Show this window to Claude.
  pause
  exit /b 1
)
echo.
echo Done. Smith reads #break_room and #meeting_room now. Name it to talk to it ("Smith, anything odd?").
echo Note: the other agents hear Smith only after their own small update (Claude prepares those).
pause
exit /b 0
:notinstalled
echo Smith is not installed yet (or was switched off).
echo Double-click _claude_install_smith_v1.1.0.bat first.
pause
exit /b 1
