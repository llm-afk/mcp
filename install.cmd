@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "PYTHONUTF8=1"
if not exist ".venv\Scripts\python.exe" goto select
set "runner=.venv\Scripts\python.exe"
goto install
:select
for %%v in (3.12 3.11) do (
    py -%%v -c "import sys;assert sys.maxsize>2**32" >nul 2>&1 && (
        set "runner=py -%%v"
        goto install
    )
)
python -c "import sys;assert sys.version_info[:2] in [(3,11),(3,12)] and sys.maxsize>2**32" >nul 2>&1 && (
    set "runner=python"
    goto install
)
where uv >nul 2>&1 || goto missing
uv venv --python 3.12 .venv || goto failed
set "runner=.venv\Scripts\python.exe"
:install
%runner% -B tools\setup_usb.py --all --codex
if errorlevel 1 goto failed
echo Installation complete. Restart Codex to reload MCP tools.
if /i "%~1"=="--no-pause" goto success
.venv\Scripts\python.exe -I -B tools\check_all.py --vendors
if errorlevel 1 echo Optional vendor setup incomplete. See README.md.
pause
:success
popd
exit /b 0
:missing
echo Install 64-bit Python 3.12 or uv and Git for Windows.
:failed
echo Setup failed. See the error above.
if /i not "%~1"=="--no-pause" pause
popd
exit /b 1
