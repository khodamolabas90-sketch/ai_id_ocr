@echo off
setlocal EnableDelayedExpansion
title ID OCR System Install / Update

REM ============================================================
REM   Editable Settings — Before use, make sure to replace these
REM   two lines with the actual address of your GitHub repository.
REM ============================================================
set "REPO_ZIP_URL=https://github.com/khodamolabas90-sketch/ai_id_ocr/archive/refs/heads/main.zip"
set "INSTALL_DIR=C:\IDOcrApp"
set "PYTHON_INSTALLER_URL=https://www.python.org/ftp/python/3.12.4/python-3.12.4-amd64.exe"
REM ============================================================

echo ============================================================
echo   ID OCR System Installation / Update
echo ============================================================
echo Install Directory: %INSTALL_DIR%
echo.

REM --- Check admin privileges; restart with elevation if needed ---
net session >nul 2>&1
if %errorlevel% NEQ 0 (
    echo This operation requires Administrator privileges. Requesting access...
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)

echo ============================================================
echo   Step 1 of 3 - Checking and Installing Python
echo ============================================================
where python >nul 2>&1
if %errorlevel% NEQ 0 (
    echo Python not found on this system; downloading and installing automatically...
    set "PY_INSTALLER=%TEMP%\python_installer.exe"
    REM Forcing TLS 1.2 for the download
    powershell -NoProfile -Command "[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12; try { Invoke-WebRequest -Uri '%PYTHON_INSTALLER_URL%' -OutFile '!PY_INSTALLER!' } catch { exit 1 }"
    if not exist "!PY_INSTALLER!" (
        echo.
        echo [Error] Python installer download failed. Check your internet connection or firewall.
        pause
        exit /b 1
    )
    echo Installing Python ^(this may take a few minutes^)...
    "!PY_INSTALLER!" /quiet InstallAllUsers=1 PrependPath=1 Include_test=0
    del "!PY_INSTALLER!" >nul 2>&1
    echo.
    echo Python installed successfully. To properly detect the new system PATH, please close
    echo this window and run this file again.
    pause
    exit /b 0
) else (
    echo Python is already installed:
    python --version
)

echo.
echo ============================================================
echo   Step 2 of 3 - Downloading / Updating code from GitHub
echo ============================================================
set "TEMP_ZIP=%TEMP%\idocr_latest.zip"
set "TEMP_EXTRACT=%TEMP%\idocr_extract"

if exist "%TEMP_EXTRACT%" rmdir /s /q "%TEMP_EXTRACT%" >nul 2>&1
if exist "%TEMP_ZIP%" del "%TEMP_ZIP%" >nul 2>&1

echo Downloading the latest version from the GitHub repository...
REM Forcing TLS 1.2 for the GitHub download
powershell -NoProfile -Command "[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12; try { Invoke-WebRequest -Uri '%REPO_ZIP_URL%' -OutFile '%TEMP_ZIP%' } catch { exit 1 }"
if not exist "%TEMP_ZIP%" (
    echo.
    echo [Error] Failed to download application code.
    echo Please check the REPO_ZIP_URL at the top of this file and your internet connection.
    pause
    exit /b 1
)

mkdir "%TEMP_EXTRACT%" >nul 2>&1
powershell -NoProfile -Command "Expand-Archive -Path '%TEMP_ZIP%' -DestinationPath '%TEMP_EXTRACT%' -Force"

REM GitHub usually places the code inside a subfolder like REPO-main
set "SOURCE_DIR="
for /d %%D in ("%TEMP_EXTRACT%\*") do set "SOURCE_DIR=%%D"
if "!SOURCE_DIR!"=="" set "SOURCE_DIR=%TEMP_EXTRACT%"

if not exist "%INSTALL_DIR%" (
    echo Creating installation folder: %INSTALL_DIR%
    mkdir "%INSTALL_DIR%"
)

echo Copying application files ^(without overwriting settings, users, and your Excel files^)...
robocopy "!SOURCE_DIR!" "%INSTALL_DIR%" /E /XF settings.json users.json database.xlsx app.log /XD __pycache__ >nul

del "%TEMP_ZIP%" >nul 2>&1
rmdir /s /q "%TEMP_EXTRACT%" >nul 2>&1

echo Application code installed/updated in %INSTALL_DIR%.

echo.
echo ============================================================
echo   Step 3 of 3 - Installing required Python packages
echo ============================================================
cd /d "%INSTALL_DIR%"
python -m pip install --upgrade pip
python -m pip install -r requirements.txt

echo.
echo ============================================================
echo   Running the Application
echo ============================================================
echo Starting the application; it will open in your browser shortly...
start "" python "%INSTALL_DIR%\app.py"

echo.
echo Installation/Update and execution completed successfully.
echo From now on, to run the application again, simply run the run.bat file
echo (No need to run this file again, unless you want to get a new version).
pause