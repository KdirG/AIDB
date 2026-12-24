@echo off
setlocal enabledelayedexpansion

set "SCRIPT_DIR=%~dp0"
for %%I in ("%SCRIPT_DIR%..") do set "REPO_ROOT=%%~fI"
set "FUZZER_DIR=%REPO_ROOT%\tests\autonomous_fuzzer"
set "VENV_DIR=%FUZZER_DIR%\.venv"

echo ============================================================================
echo AIDB LLM-Driven E2E Test Harness (5-Dialect Enterprise Runner)
echo ============================================================================

if not exist "%VENV_DIR%\Scripts\python.exe" (
    echo [Setup] Creating Python virtual environment in %VENV_DIR%...
    python -m venv "%VENV_DIR%"
    if errorlevel 1 (
        echo [Error] Failed to create virtual environment. Ensure Python 3.10+ is on PATH.
        exit /b 1
    )
    echo [Setup] Installing fuzzer dependencies...
    "%VENV_DIR%\Scripts\pip.exe" install --upgrade pip
    "%VENV_DIR%\Scripts\pip.exe" install -r "%FUZZER_DIR%\requirements.txt"
    if errorlevel 1 (
        echo [Error] Failed to install dependencies from requirements.txt.
        exit /b 1
    )
)

pushd "%REPO_ROOT%"
"%VENV_DIR%\Scripts\python.exe" -m tests.autonomous_fuzzer.runner %*
set "EXIT_CODE=%ERRORLEVEL%"
popd

exit /b %EXIT_CODE%