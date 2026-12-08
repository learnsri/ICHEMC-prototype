@echo off
setlocal EnableExtensions
cd /d "%~dp0"
rem Usage: START_WINDOWS.bat [--setup]   (--setup forces dependency reinstall)
set "VPY=.venv\Scripts\python.exe"
set "STAMP=.venv\requirements.installed"

if exist "%VPY%" goto have_venv
set "PYCMD="
where py >nul 2>nul
if not errorlevel 1 (
  py -3 -c "import sys;sys.exit(0 if sys.version_info>=(3,11) else 1)" >nul 2>nul
  if not errorlevel 1 set "PYCMD=py -3"
)
if defined PYCMD goto make_venv
where python >nul 2>nul
if not errorlevel 1 (
  python -c "import sys;sys.exit(0 if sys.version_info>=(3,11) else 1)" >nul 2>nul
  if not errorlevel 1 set "PYCMD=python"
)
if defined PYCMD goto make_venv
echo ERROR: Python 3.11 or newer was not found. Install it from https://www.python.org/downloads/ and run this file again.
pause
exit /b 1

:make_venv
echo Creating virtual environment in .venv ...
%PYCMD% -m venv .venv
if errorlevel 1 (
  echo ERROR: could not create .venv ^(venv module missing?^).
  pause
  exit /b 1
)

:have_venv
set "NEED=0"
if /i "%~1"=="--setup" set "NEED=1"
if not exist "%STAMP%" set "NEED=1"
if "%NEED%"=="1" goto install
fc /b requirements.txt "%STAMP%" >nul 2>nul
if errorlevel 1 goto install
goto run

:install
echo Installing dependencies ^(internet required the first time^) ...
"%VPY%" -m pip install -r requirements.txt
if errorlevel 1 (
  echo ERROR: dependency installation failed. Check your internet connection and run again, or run START_WINDOWS.bat --setup.
  pause
  exit /b 1
)
copy /y requirements.txt "%STAMP%" >nul

:run
"%VPY%" app.py
set "RC=%errorlevel%"
if not "%RC%"=="0" echo App exited with code %RC%. If the message above says the port is in use, close the other program and run again.
pause
exit /b %RC%
