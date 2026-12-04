@echo off
setlocal
set "CAMPUS_DATA_DIR=%~dp0data"
set "APP_EXE=%~dp0src-tauri\target\release\campus-job-tracker.exe"
set "NEEDS_BUILD=0"
if not exist "%APP_EXE%" set "NEEDS_BUILD=1"
if exist "%APP_EXE%" (
  for /f %%I in ('powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\desktop-needs-build.ps1" -ProjectRoot "%~dp0."') do set "NEEDS_BUILD=%%I"
)
if "%NEEDS_BUILD%"=="1" (
  echo Updating the desktop app from the latest source...
  call npm run desktop:build
  if errorlevel 1 (
    echo Desktop build failed. Please review the error above.
    pause
    exit /b 1
  )
)
if not exist "%APP_EXE%" (
  echo Desktop app executable was not created.
  pause
  exit /b 1
)
start "" "%APP_EXE%"
