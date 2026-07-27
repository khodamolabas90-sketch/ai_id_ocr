@echo off
setlocal EnableExtensions
title AI ID OCR

set "INSTALL_DIR=C:\IDOcrApp"
if not exist "%INSTALL_DIR%\app.py" (
    echo [ERROR] The application is not installed in %INSTALL_DIR%.
    echo Run install_or_update.bat first.
    pause
    exit /b 1
)

set "APP_PYTHON=%INSTALL_DIR%\.venv\Scripts\python.exe"
if not exist "%APP_PYTHON%" (
    echo [ERROR] The private Python environment is missing.
    echo Run install_or_update.bat to repair the installation.
    pause
    exit /b 1
)

cd /d "%INSTALL_DIR%"
"%APP_PYTHON%" -c "import flask, waitress, openpyxl, defusedxml, PIL, pillow_heif, requests, jdatetime, openai, anthropic" >nul 2>&1
if errorlevel 1 (
    echo [ERROR] One or more required packages are missing.
    echo Run install_or_update.bat to repair the installation.
    pause
    exit /b 1
)

echo Starting AI ID OCR on http://127.0.0.1:5000 ...
"%APP_PYTHON%" "%INSTALL_DIR%\app.py"
set "APP_EXIT=%ERRORLEVEL%"
echo.
echo Application stopped with exit code %APP_EXIT%.
pause
exit /b %APP_EXIT%
