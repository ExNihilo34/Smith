@echo off
setlocal
rem Runs the built-in self-tests and the self-check. Changes nothing.
set "HOME_DIR=%~dp0"
if "%HOME_DIR:~-1%"=="\" set "HOME_DIR=%HOME_DIR:~0,-1%"
if not exist "%HOME_DIR%\CURRENT" goto notinstalled
set "CUR="
set /p CUR=<"%HOME_DIR%\CURRENT"
if not defined CUR goto notinstalled
set "CODE_DIR=%HOME_DIR%\%CUR%"
set "PY=%CODE_DIR%\.venv\Scripts\python.exe"
if not exist "%PY%" goto notinstalled
pushd "%CODE_DIR%"
"%PY%" -W ignore -m unittest discover -s tests -t .
if errorlevel 1 echo SELF-TESTS FAILED. Show this window to Claude.
popd
"%PY%" "%CODE_DIR%\run_smith.py" doctor --home "%HOME_DIR%"
pause
exit /b 0
:notinstalled
echo Smith is not installed yet (or was switched off).
echo Double-click _claude_install_smith_v1.1.0.bat first.
pause
exit /b 1
