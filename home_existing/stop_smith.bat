@echo off
setlocal
rem Pauses Smith by creating a file named PAUSED in its folder. That is all this does.
rem The 2-minute Windows task keeps running, but each look sees PAUSED and checks nothing.
rem start_smith.bat removes the file again.
set "HOME_DIR=%~dp0"
if "%HOME_DIR:~-1%"=="\" set "HOME_DIR=%HOME_DIR:~0,-1%"
> "%HOME_DIR%\PAUSED" echo Paused by stop_smith.bat on %DATE% %TIME%
echo Smith is paused. It will not check or post anything until you
echo double-click start_smith.bat.
pause
exit /b 0
