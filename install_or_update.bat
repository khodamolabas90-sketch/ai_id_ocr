@echo off
setlocal EnableExtensions
title AI ID OCR Installer

ver | findstr /C:"6.1." /C:"6.2." >nul
if not errorlevel 1 (
    echo Windows 7 or Windows 8.0 detected.
    call "%~dp0install_or_update_win7.bat"
    exit /b %ERRORLEVEL%
)

call "%~dp0install_or_update_modern.bat"
exit /b %ERRORLEVEL%
