@echo off
title running system (OCR)

set "INSTALL_DIR=C:\IDOcrApp"

if not exist "%INSTALL_DIR%\app.py" (
    echo program not installed.
    echo please first run install_or_update.bat.
    pause
    exit /b 1
)

cd /d "%INSTALL_DIR%"
echo program is running ......
python app.py

echo.
echo program stopped.
pause
