@echo off
title اجرای سامانه استخراج اطلاعات هویتی (OCR)

set "INSTALL_DIR=C:\IDOcrApp"

if not exist "%INSTALL_DIR%\app.py" (
    echo برنامه هنوز نصب نشده است.
    echo لطفا ابتدا فایل install_or_update.bat را اجرا کنید.
    pause
    exit /b 1
)

cd /d "%INSTALL_DIR%"
echo در حال اجرای برنامه؛ چند لحظه دیگر در مرورگر باز می‌شود...
python app.py

echo.
echo برنامه متوقف شد.
pause
