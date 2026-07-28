@echo off
setlocal EnableExtensions EnableDelayedExpansion
title AI ID OCR Legacy Install - Windows 7 / 8.0

set "REPO_ZIP_URL=https://github.com/khodamolabas90-sketch/ai_id_ocr/archive/refs/heads/main.zip"
set "INSTALL_DIR=C:\IDOcrApp"
set "PYTHON_URL_X64=https://www.python.org/ftp/python/3.8.10/python-3.8.10-amd64.exe"

net session >nul 2>&1
if errorlevel 1 (
    echo Administrator access is required. Requesting elevation...
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)

echo ============================================================
echo LEGACY MODE: Windows 7 / Windows 8.0
echo ============================================================
echo Python 3.8 is end-of-life and receives no security updates.
echo Keep this application local-only and plan an OS upgrade.
echo Windows 7 SP1 and current root certificates are required.
echo ============================================================
pause

if /I "%PROCESSOR_ARCHITECTURE%"=="x86" if not defined PROCESSOR_ARCHITEW6432 (
    echo [ERROR] A 64-bit Windows installation is required.
    echo The HEIC decoder used by this application has no supported 32-bit Windows wheel.
    pause
    exit /b 1
)

set "PY_CMD="
py -3.8 -c "import sys; raise SystemExit(0 if sys.version_info[:2] == (3,8) else 1)" >nul 2>&1
if not errorlevel 1 set "PY_CMD=py -3.8"
if not defined PY_CMD (
    python -c "import sys; raise SystemExit(0 if sys.version_info[:2] == (3,8) else 1)" >nul 2>&1
    if not errorlevel 1 set "PY_CMD=python"
)

if not defined PY_CMD (
    set "PYTHON_URL=%PYTHON_URL_X64%"
    set "PY_INSTALLER=%TEMP%\idocr_python_3.8.10.exe"
    if not exist "!PY_INSTALLER!" (
        echo Downloading Python 3.8.10 with certutil...
        certutil.exe -urlcache -split -f "!PYTHON_URL!" "!PY_INSTALLER!" >nul 2>&1
    )
    if not exist "!PY_INSTALLER!" (
        echo [ERROR] Secure automatic download is unavailable on this PC.
        echo 1. Download this file in a browser:
        echo    !PYTHON_URL!
        echo 2. Save it as: !PY_INSTALLER!
        echo 3. Run this installer again.
        pause
        exit /b 1
    )
    "!PY_INSTALLER!" /quiet InstallAllUsers=1 PrependPath=1 Include_test=0
    if errorlevel 1 (
        echo [ERROR] Python installation failed.
        pause
        exit /b 1
    )
    del /q "!PY_INSTALLER!" >nul 2>&1
    set "PY_CMD=py -3.8"
)

set "TEMP_ZIP=%TEMP%\idocr_latest.zip"
set "TEMP_EXTRACT=%TEMP%\idocr_extract"
if exist "%TEMP_EXTRACT%" rmdir /s /q "%TEMP_EXTRACT%" >nul 2>&1
if not exist "%TEMP_ZIP%" (
    echo Downloading application with certutil...
    certutil.exe -urlcache -split -f "%REPO_ZIP_URL%" "%TEMP_ZIP%" >nul 2>&1
)
if not exist "%TEMP_ZIP%" (
    echo [ERROR] Secure automatic download is unavailable on this PC.
    echo 1. Download this ZIP in a browser:
    echo    %REPO_ZIP_URL%
    echo 2. Save it as: %TEMP_ZIP%
    echo 3. Run this installer again.
    pause
    exit /b 1
)

mkdir "%TEMP_EXTRACT%" >nul 2>&1
set "UNZIP_VBS=%TEMP%\idocr_unzip.vbs"
> "%UNZIP_VBS%" echo Set sh = CreateObject("Shell.Application")
>>"%UNZIP_VBS%" echo Set src = sh.NameSpace("%TEMP_ZIP%")
>>"%UNZIP_VBS%" echo Set dst = sh.NameSpace("%TEMP_EXTRACT%")
>>"%UNZIP_VBS%" echo If src Is Nothing Or dst Is Nothing Then WScript.Quit 2
>>"%UNZIP_VBS%" echo dst.CopyHere src.Items, 20
>>"%UNZIP_VBS%" echo For i = 1 To 120
>>"%UNZIP_VBS%" echo   If dst.Items.Count ^>= src.Items.Count Then Exit For
>>"%UNZIP_VBS%" echo   WScript.Sleep 500
>>"%UNZIP_VBS%" echo Next
cscript //nologo "%UNZIP_VBS%"
if errorlevel 1 (
    echo [ERROR] ZIP extraction failed.
    pause
    exit /b 1
)
del /q "%UNZIP_VBS%" >nul 2>&1

set /a EXTRACT_WAIT=0
:wait_for_source
set "SOURCE_DIR="
for /d %%D in ("%TEMP_EXTRACT%\*") do if not defined SOURCE_DIR set "SOURCE_DIR=%%~fD"
if not defined SOURCE_DIR set "SOURCE_DIR=%TEMP_EXTRACT%"
if exist "!SOURCE_DIR!\app.py" goto :source_ready
set /a EXTRACT_WAIT+=1
if !EXTRACT_WAIT! GEQ 120 (
    echo [ERROR] Downloaded archive did not finish extracting or does not contain app.py.
    pause
    exit /b 1
)
ping -n 2 127.0.0.1 >nul
goto :wait_for_source

:source_ready

if not exist "%INSTALL_DIR%" mkdir "%INSTALL_DIR%"
robocopy "!SOURCE_DIR!" "%INSTALL_DIR%" /E /R:2 /W:1 /XF settings.json users.json roles.json usage_ledger.json google_drive_token.json *.xlsx app.log /XD .git .venv __pycache__ _ai_id_ocr_jpeg _ai_id_ocr_drive >nul
if errorlevel 8 (
    echo [ERROR] Copying application files failed.
    pause
    exit /b 1
)

if not exist "%INSTALL_DIR%\.venv\Scripts\python.exe" (
    %PY_CMD% -m venv "%INSTALL_DIR%\.venv"
    if errorlevel 1 (
        echo [ERROR] Could not create the private Python environment.
        pause
        exit /b 1
    )
)

set "APP_PYTHON=%INSTALL_DIR%\.venv\Scripts\python.exe"
"%APP_PYTHON%" -m pip install --upgrade "pip==23.3.2"
if errorlevel 1 goto :package_error
"%APP_PYTHON%" -m pip install --upgrade -r "%INSTALL_DIR%\requirements-win7.txt"
if errorlevel 1 goto :package_error

del /q "%TEMP_ZIP%" >nul 2>&1
rmdir /s /q "%TEMP_EXTRACT%" >nul 2>&1
echo.
echo Legacy installation/update completed.
start "" "%INSTALL_DIR%\run.bat"
exit /b 0

:package_error
echo [ERROR] Installing legacy Python packages failed.
echo A package may no longer publish Windows 7 compatible files.
pause
exit /b 1
