@echo off
chcp 65001 >nul
echo ============================================================
echo  SKYTV HD RED - Windows 11 64-bit BDA Driver Installer
echo ============================================================
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Install-SkyTvDriver.ps1" -Action Install
echo.
pause
