@echo off
setlocal
pushd "%~dp0" || exit /b 2
set "PY=vendor\arkrogue\.local\py\python.exe"
if exist "%PY%" goto ready
powershell.exe -NoProfile -NonInteractive -ExecutionPolicy RemoteSigned -File "tools\bootstrap.ps1"
if errorlevel 1 (
    popd
    exit /b 2
)
:ready
"%PY%" -I -B -X utf8 "tools\simpool.py" %*
set "rc=%errorlevel%"
popd
exit /b %rc%
