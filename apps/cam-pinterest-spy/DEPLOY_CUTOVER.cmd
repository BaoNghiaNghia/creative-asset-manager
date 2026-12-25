@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title CAM Pinterest Spy - One-Click Cutover Deploy (Machine 2 / Machine 3)

set "NODE_EXE="
for /d %%D in ("D:\CodeLocalEnv\node-v24*-win-x64") do if exist "%%~fD\node.exe" set "NODE_EXE=%%~fD\node.exe"
if not defined NODE_EXE (
  if exist "C:\Program Files\nodejs\node.exe" set "NODE_EXE=C:\Program Files\nodejs\node.exe"
)
if not defined NODE_EXE set "NODE_EXE=node"

echo [1/4] Generating extension icons...
"%NODE_EXE%" scripts\build-icons.mjs
if errorlevel 1 ( echo [ERROR] Node 24+ is required. & pause & exit /b 1 )

echo [2/4] Importing scout.local.env pairing ^& Pin/Quote histories into SQLite...
"%NODE_EXE%" scripts\import-legacy-scout.mjs %*

echo [3/4] Registering ^& starting Windows Task Scheduler Watchdog (Port 4337)...
"%NODE_EXE%" scripts\register-supervisor.mjs

echo [4/4] Opening chrome://extensions/ ^& Diagnostics Dashboard (http://127.0.0.1:4337/)...
if exist "C:\Program Files\Google\Chrome\Application\chrome.exe" (
  start "" "C:\Program Files\Google\Chrome\Application\chrome.exe" "chrome://extensions/" "http://127.0.0.1:4337/"
)

echo.
echo ======================================================================
echo   DEPLOYMENT COMPLETE!
echo   1. In Chrome (chrome://extensions/), enable Developer mode
echo   2. Click "Load unpacked" and select: %~dp0extension
echo   3. Open https://www.pinterest.com/ and click CHAY on CAM PIN SPY!
echo ======================================================================
pause
