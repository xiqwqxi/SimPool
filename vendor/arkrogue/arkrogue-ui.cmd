@echo off
setlocal
call "%~dp0arkrogue.cmd" ui %*
exit /b %errorlevel%
