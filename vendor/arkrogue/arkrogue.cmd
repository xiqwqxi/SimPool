@echo off
setlocal
set "PYTHONUTF8=1"
set "PYTHONPATH=%~dp0src;%PYTHONPATH%"
if exist "%~dp0python\python.exe" (
    "%~dp0python\python.exe" -m arkrogue %*
) else (
    python -m arkrogue %*
)
exit /b %errorlevel%
