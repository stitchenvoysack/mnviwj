@echo off
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
if /i "%~1"=="--setup" goto setup
if not exist ".isolated\Scripts\pythonw.exe" goto setup
start "" ".isolated\Scripts\pythonw.exe" -X utf8 "launch\launcher.py"
exit /b 0

:setup
title Line Item
chcp 65001 >nul
set "BOOT="
for %%V in (3.14 3.13 3.12) do if not defined BOOT (
  py -%%V -c "pass" >nul 2>nul && set "BOOT=py -%%V"
)
if not defined BOOT python -c "import sys;sys.exit(sys.version_info<(3,12))" >nul 2>nul && set "BOOT=python"
if not defined BOOT (
  echo Python 3.12 or newer is required: https://www.python.org/downloads/
  pause
  exit /b 1
)
%BOOT% -X utf8 "launch\launcher.py" --setup
if errorlevel 1 (
  pause
  exit /b 1
)
timeout /t 5 >nul
exit /b 0
