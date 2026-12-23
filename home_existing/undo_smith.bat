@echo off
setlocal
rem Lists the fixes Smith made and lets you undo one by typing its number.
set "HOME_DIR=%~dp0"
if "%HOME_DIR:~-1%"=="\" set "HOME_DIR=%HOME_DIR:~0,-1%"
if not exist "%HOME_DIR%\CURRENT" goto notinstalled
set "CUR="
set /p CUR=<"%HOME_DIR%\CURRENT"
if not defined CUR goto notinstalled
set "CODE_DIR=%HOME_DIR%\%CUR%"
set "PY=%CODE_DIR%\.venv\Scripts\python.exe"
if not exist "%PY%" goto notinstalled
"%PY%" "%CODE_DIR%\run_smith.py" fixes --home "%HOME_DIR%"
echo.
"%PY%" "%CODE_DIR%\run_smith.py" undo --home "%HOME_DIR%"
pause
exit /b 0
:notinstalled
echo Smith is not installed yet (or was switched off).
echo Double-click _claude_install_smith_v1.1.0.bat first.
pause
exit /b 1
