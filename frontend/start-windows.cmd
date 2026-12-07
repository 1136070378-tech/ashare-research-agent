@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0.." || goto badpath
if exist ".venv" goto dotvenv
if exist "venv" goto venv
if defined VIRTUAL_ENV goto active
rem Inventory only; the Windows Python Install Manager must never install.
set "PYTHON_MANAGER_AUTOMATIC_INSTALL=false"
where py.exe >nul 2>nul
if not errorlevel 1 (
    py.exe -0p 2>nul | findstr /i /l /c:"python.exe" >nul
    if not errorlevel 1 goto pylauncher
)
for /f "delims=" %%P in ('where python.exe 2^>nul ^| findstr /v /i /l /c:"\Microsoft\WindowsApps\"') do (
    set "interpreter=%%P"
    goto run
)
echo 启动失败：未找到现有 Python 3。请先配置项目运行环境。
popd
exit /b 1

:dotvenv
set "interpreter=.venv\Scripts\python.exe"
goto checked
:venv
set "interpreter=venv\Scripts\python.exe"
goto checked
:active
set "interpreter=%VIRTUAL_ENV%\Scripts\python.exe"
:checked
if exist "%interpreter%" goto run
echo 启动失败：选中的虚拟环境缺少 Scripts\python.exe。请修复该项目环境。
popd
exit /b 1

:pylauncher
py.exe -3 -B -X utf8 -m frontend.launcher
goto done
:run
"%interpreter%" -B -X utf8 -m frontend.launcher
:done
set "result=%errorlevel%"
if not "%result%"=="0" echo 启动未完成。请查看上方信息并检查所选 Python 环境。
popd
exit /b %result%

:badpath
echo 启动失败：无法进入项目目录。
exit /b 1
