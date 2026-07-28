@echo off
setlocal EnableExtensions EnableDelayedExpansion
title AI ID OCR Install / Update - Windows 8.1, 10, 11

set "REPO_ZIP_URL=https://github.com/khodamolabas90-sketch/ai_id_ocr/archive/refs/heads/main.zip"
set "INSTALL_DIR=C:\IDOcrApp"
set "PYTHON_VERSION=3.12.10"
set "PYTHON_TAG=3.12"
set "PYTHON_URL_X64=https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe"
set "WINDOWS_LABEL=Windows 10 / 11"

ver | findstr /C:"6.3." >nul
if not errorlevel 1 (
    rem Python 3.12 dropped Windows 8.1; 3.11.9 is the final CPython
    rem release with an official Windows 8.1 installer.
    set "PYTHON_VERSION=3.11.9"
    set "PYTHON_TAG=3.11"
    set "PYTHON_URL_X64=https://www.python.org/ftp/python/3.11.9/python-3.11.9-amd64.exe"
    set "WINDOWS_LABEL=Windows 8.1"
)

net session >nul 2>&1
if errorlevel 1 (
    echo Administrator access is required. Requesting elevation...
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)

echo ============================================================
echo AI ID OCR - !WINDOWS_LABEL! installer
echo Python target: !PYTHON_VERSION!
echo ============================================================

if /I "%PROCESSOR_ARCHITECTURE%"=="x86" if not defined PROCESSOR_ARCHITEW6432 (
    echo [ERROR] A 64-bit Windows installation is required.
    echo The HEIC decoder used by this application has no supported 32-bit Windows wheel.
    pause
    exit /b 1
)

set "PY_CMD="
py -!PYTHON_TAG! -c "import sys; raise SystemExit(0 if sys.version_info >= (3,11) else 1)" >nul 2>&1
if not errorlevel 1 set "PY_CMD=py -!PYTHON_TAG!"
if not defined PY_CMD (
    py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3,11) else 1)" >nul 2>&1
    if not errorlevel 1 set "PY_CMD=py -3"
)
if not defined PY_CMD (
    python -c "import sys; raise SystemExit(0 if sys.version_info >= (3,11) else 1)" >nul 2>&1
    if not errorlevel 1 set "PY_CMD=python"
)

if not defined PY_CMD (
    set "PYTHON_URL=%PYTHON_URL_X64%"
    set "PY_INSTALLER=%TEMP%\idocr_python_%PYTHON_VERSION%.exe"
    if exist "!PY_INSTALLER!" del /q "!PY_INSTALLER!" >nul 2>&1
    echo Downloading Python %PYTHON_VERSION%...
    powershell -NoProfile -Command "[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; Invoke-WebRequest -UseBasicParsing -Uri '!PYTHON_URL!' -OutFile '!PY_INSTALLER!'" >nul 2>&1
    if not exist "!PY_INSTALLER!" (
        certutil.exe -urlcache -split -f "!PYTHON_URL!" "!PY_INSTALLER!" >nul 2>&1
    )
    if not exist "!PY_INSTALLER!" (
        echo [ERROR] Python download failed.
        echo Download and install this file manually, then run this installer again:
        echo !PYTHON_URL!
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
    set "PY_CMD=py -!PYTHON_TAG!"
)

set "TEMP_ZIP=%TEMP%\idocr_latest.zip"
set "TEMP_EXTRACT=%TEMP%\idocr_extract"
if exist "%TEMP_ZIP%" del /q "%TEMP_ZIP%" >nul 2>&1
if exist "%TEMP_EXTRACT%" rmdir /s /q "%TEMP_EXTRACT%" >nul 2>&1

echo Downloading the latest application release...
powershell -NoProfile -Command "[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; Invoke-WebRequest -UseBasicParsing -Uri '%REPO_ZIP_URL%' -OutFile '%TEMP_ZIP%'" >nul 2>&1
if not exist "%TEMP_ZIP%" (
    certutil.exe -urlcache -split -f "%REPO_ZIP_URL%" "%TEMP_ZIP%" >nul 2>&1
)
if not exist "%TEMP_ZIP%" (
    echo [ERROR] Application download failed.
    echo URL: %REPO_ZIP_URL%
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

if exist "%INSTALL_DIR%\.venv\Scripts\python.exe" (
    "%INSTALL_DIR%\.venv\Scripts\python.exe" -c "import sys; raise SystemExit(0 if sys.version_info >= (3,11) else 1)" >nul 2>&1
    if errorlevel 1 (
        echo Replacing an incompatible private Python environment...
        rmdir /s /q "%INSTALL_DIR%\.venv"
    )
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
"%APP_PYTHON%" -m pip install --upgrade pip
if errorlevel 1 goto :package_error
"%APP_PYTHON%" -m pip install --upgrade -r "%INSTALL_DIR%\requirements.txt"
if errorlevel 1 goto :package_error

del /q "%TEMP_ZIP%" >nul 2>&1
rmdir /s /q "%TEMP_EXTRACT%" >nul 2>&1
echo.
echo Installation/update completed successfully.
start "" "%INSTALL_DIR%\run.bat"
exit /b 0

:package_error
echo [ERROR] Installing Python packages failed.
echo Check the internet connection and run this installer again.
pause
exit /b 1
