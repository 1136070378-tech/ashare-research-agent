@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
call "%~dp0frontend\start-windows.cmd"
set "result=%errorlevel%"
if not "%result%"=="0" pause
exit /b %result%
