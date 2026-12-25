@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title CAM Pinterest Spy - Import Legacy scan_pinterest

set "NODE_EXE="
for /d %%D in ("D:\CodeLocalEnv\node-v24*-win-x64") do if exist "%%~fD\node.exe" set "NODE_EXE=%%~fD\node.exe"
if not defined NODE_EXE set "NODE_EXE=node"

echo Importing pairing (scout.local.env) and Pin/Quote histories into SQLite...
"%NODE_EXE%" scripts\import-legacy-scout.mjs %*
if errorlevel 1 (
  echo.
  echo [WARNING] Could not auto-locate scan_pinterest. Pass path explicitly:
  echo   IMPORT_FROM_SCAN_PINTEREST.cmd "D:\Bot_Tool_Auto_Game\scan_pinterest"
  pause
  exit /b 1
)
echo.
echo [OK] Pairing and history imported into data\cam-pinterest-spy.sqlite!
pause
