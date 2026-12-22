@echo off
powershell -ExecutionPolicy Bypass -File "%~dp0run-tests.ps1"
if %ERRORLEVEL% NEQ 0 (
    echo Test suite failed with exit code %ERRORLEVEL%.
    exit /b %ERRORLEVEL%
)
