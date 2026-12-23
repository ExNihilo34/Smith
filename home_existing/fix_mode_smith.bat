@echo off
setlocal
rem Shows whether Smith is watch-only (the default) or allowed to fix, and lets you switch.
set "HOME_DIR=%~dp0"
if "%HOME_DIR:~-1%"=="\" set "HOME_DIR=%HOME_DIR:~0,-1%"
if not exist "%HOME_DIR%\CURRENT" goto notinstalled
set "CUR="
set /p CUR=<"%HOME_DIR%\CURRENT"
if not defined CUR goto notinstalled
set "CODE_DIR=%HOME_DIR%\%CUR%"
set "PY=%CODE_DIR%\.venv\Scripts\python.exe"
if not exist "%PY%" goto notinstalled
"%PY%" "%CODE_DIR%\run_smith.py" mode --home "%HOME_DIR%"
echo.
echo   WATCH = Smith only flags problems and changes nothing (the safe default).
echo   FIX   = Smith also fixes three kinds of problem by itself: stray copies of key
echo           files, changed startup scripts and old one-off helper scripts. It saves a
echo           before-copy first and tells you in Discord how to undo each fix
echo           (undo_smith.bat). It never touches money, accounts or the Robinhood token.
echo.
set "ANSWER="
set /p "ANSWER=Type WATCH or FIX and press Enter (or just Enter to leave it as it is): "
if /i "%ANSWER%"=="WATCH" "%PY%" "%CODE_DIR%\run_smith.py" mode watch --home "%HOME_DIR%"
if /i "%ANSWER%"=="FIX" "%PY%" "%CODE_DIR%\run_smith.py" mode fix --home "%HOME_DIR%"
if "%ANSWER%"=="" echo Nothing was changed.
pause
exit /b 0
:notinstalled
echo Smith is not installed yet (or was switched off).
echo Double-click _claude_install_smith_v1.1.0.bat first.
pause
exit /b 1
