@echo off
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup.ps1" 1>&2
if errorlevel 1 exit /b 1
"%~dp0.runtime\python\python.exe" -B -m xds110_mcp %*
exit /b %errorlevel%
