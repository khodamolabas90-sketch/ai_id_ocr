@echo off
setlocal EnableDelayedExpansion
title نصب / به‌روزرسانی سامانه استخراج اطلاعات هویتی (OCR)

REM ============================================================
REM   تنظیمات قابل ویرایش — پیش از استفاده حتما این دو خط را با
REM   آدرس واقعی مخزن گیت‌هاب خودتان جایگزین کنید.
REM   نمونه: اگر مخزن شما https://github.com/USERNAME/REPO است،
REM   آدرس زیر را با شاخه پیش‌فرض (main یا master) پر کنید.
REM ============================================================
set "REPO_ZIP_URL=https://github.com/USERNAME/REPO/archive/refs/heads/main.zip"
set "INSTALL_DIR=C:\IDOcrApp"
set "PYTHON_INSTALLER_URL=https://www.python.org/ftp/python/3.12.4/python-3.12.4-amd64.exe"
REM ============================================================

echo ============================================================
echo   نصب / به‌روزرسانی سامانه استخراج اطلاعات هویتی
echo ============================================================
echo محل نصب: %INSTALL_DIR%
echo.

REM --- بررسی دسترسی ادمین؛ در صورت نیاز، اجرای مجدد با دسترسی بالا ---
net session >nul 2>&1
if %errorlevel% NEQ 0 (
    echo این عملیات به دسترسی ادمین نیاز دارد. در حال درخواست دسترسی...
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)

echo ============================================================
echo   مرحله ۱ از ۳ - بررسی و نصب پایتون
echo ============================================================
where python >nul 2>&1
if %errorlevel% NEQ 0 (
    echo پایتون روی این سیستم پیدا نشد؛ در حال دانلود و نصب خودکار...
    set "PY_INSTALLER=%TEMP%\python_installer.exe"
    powershell -NoProfile -Command "try { Invoke-WebRequest -Uri '%PYTHON_INSTALLER_URL%' -OutFile '!PY_INSTALLER!' } catch { exit 1 }"
    if not exist "!PY_INSTALLER!" (
        echo.
        echo [خطا] دانلود نصب‌کننده پایتون ناموفق بود. اتصال اینترنت را بررسی کنید.
        pause
        exit /b 1
    )
    echo در حال نصب پایتون ^(ممکن است چند دقیقه طول بکشد^)...
    "!PY_INSTALLER!" /quiet InstallAllUsers=1 PrependPath=1 Include_test=0
    del "!PY_INSTALLER!" >nul 2>&1
    echo.
    echo پایتون نصب شد. برای شناسایی صحیح PATH جدید سیستم، لطفا این پنجره
    echo را ببندید و دوباره همین فایل را اجرا کنید.
    pause
    exit /b 0
) else (
    echo پایتون از قبل نصب است:
    python --version
)

echo.
echo ============================================================
echo   مرحله ۲ از ۳ - دریافت / به‌روزرسانی کد برنامه از گیت‌هاب
echo ============================================================
set "TEMP_ZIP=%TEMP%\idocr_latest.zip"
set "TEMP_EXTRACT=%TEMP%\idocr_extract"

if exist "%TEMP_EXTRACT%" rmdir /s /q "%TEMP_EXTRACT%" >nul 2>&1
if exist "%TEMP_ZIP%" del "%TEMP_ZIP%" >nul 2>&1

echo در حال دانلود آخرین نسخه از مخزن گیت‌هاب...
powershell -NoProfile -Command "try { Invoke-WebRequest -Uri '%REPO_ZIP_URL%' -OutFile '%TEMP_ZIP%' } catch { exit 1 }"
if not exist "%TEMP_ZIP%" (
    echo.
    echo [خطا] دانلود کد برنامه ناموفق بود.
    echo لطفا آدرس REPO_ZIP_URL در ابتدای همین فایل و اتصال اینترنت را بررسی کنید.
    pause
    exit /b 1
)

mkdir "%TEMP_EXTRACT%" >nul 2>&1
powershell -NoProfile -Command "Expand-Archive -Path '%TEMP_ZIP%' -DestinationPath '%TEMP_EXTRACT%' -Force"

REM گیت‌هاب معمولا کد را داخل یک زیرپوشه با نامی مثل REPO-main قرار می‌دهد
set "SOURCE_DIR="
for /d %%D in ("%TEMP_EXTRACT%\*") do set "SOURCE_DIR=%%D"
if "!SOURCE_DIR!"=="" set "SOURCE_DIR=%TEMP_EXTRACT%"

if not exist "%INSTALL_DIR%" (
    echo پوشه نصب ساخته می‌شود: %INSTALL_DIR%
    mkdir "%INSTALL_DIR%"
)

echo در حال کپی فایل‌های برنامه ^(بدون دست‌زدن به تنظیمات، کاربران و اکسل شما^)...
robocopy "!SOURCE_DIR!" "%INSTALL_DIR%" /E /XF settings.json users.json database.xlsx app.log /XD __pycache__ >nul

del "%TEMP_ZIP%" >nul 2>&1
rmdir /s /q "%TEMP_EXTRACT%" >nul 2>&1

echo کد برنامه در %INSTALL_DIR% نصب/به‌روزرسانی شد.

echo.
echo ============================================================
echo   مرحله ۳ از ۳ - نصب پکیج‌های پایتون مورد نیاز
echo ============================================================
cd /d "%INSTALL_DIR%"
python -m pip install --upgrade pip
python -m pip install -r requirements.txt

echo.
echo ============================================================
echo   اجرای برنامه
echo ============================================================
echo در حال اجرای برنامه؛ چند لحظه دیگر در مرورگر باز می‌شود...
start "" python "%INSTALL_DIR%\app.py"

echo.
echo نصب/به‌روزرسانی و اجرا با موفقیت انجام شد.
echo از این پس، برای اجرای دوباره برنامه، کافیست فایل run.bat را اجرا کنید
echo (نیازی به اجرای دوباره این فایل نیست، مگر برای دریافت نسخه جدید).
pause
