@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title CAM Pinterest Spy - Setup for DESKTOP-KLNUCK8

set "NODE_EXE="
for /d %%D in ("D:\CodeLocalEnv\node-v24*-win-x64") do if exist "%%~fD\node.exe" set "NODE_EXE=%%~fD\node.exe"
if not defined NODE_EXE (
  for /d %%D in ("D:\CodeLocalEnv\node-v22*-win-x64") do if exist "%%~fD\node.exe" set "NODE_EXE=%%~fD\node.exe"
)
if not defined NODE_EXE (
  if exist "%ProgramFiles%\nodejs\node.exe" set "NODE_EXE=%ProgramFiles%\nodejs\node.exe"
)
if not defined NODE_EXE set "NODE_EXE=node"

echo ======================================================================
echo   CAM PINTEREST SPY - SETUP TREN MAY 2 (DESKTOP-KLNUCK8)
echo ======================================================================
echo [1/6] Kiem tra Node.js (node:sqlite) va tao icon...
"%NODE_EXE%" -e "import('node:sqlite').then(m=>{if(!m.DatabaseSync)process.exit(1);console.log('Node OK:',process.version)}).catch(e=>{console.error('Require Node >= 22.5 (node:sqlite), found '+process.version);process.exit(1)})"
if errorlevel 1 (
  echo [ERROR] Can Node.js v22.5+ hoac v24+ tren DESKTOP-KLNUCK8.
  pause
  exit /b 1
)
"%NODE_EXE%" scripts\build-icons.mjs

echo [2/6] Chay kiem thu tu dong (6 test suites)...
"%NODE_EXE%" --test tests\pinterest-spy.test.mjs tests\pinterest-dom.test.mjs
if errorlevel 1 (
  echo [ERROR] Self-test that bai. Dung cai dat.
  pause
  exit /b 1
)

echo [3/6] Nap scout.local.env va lich su Pin/Quote tu scan_pinterest...
"%NODE_EXE%" scripts\import-legacy-scout.mjs %*

echo [4/6] Dang ky Windows Scheduled Task "CAM Pinterest Spy Supervisor" (Port 4337)...
"%NODE_EXE%" scripts\register-supervisor.mjs

echo [5/6] Xac minh ket noi Local SQLite 4337 ^& CAM Production...
"%NODE_EXE%" -e "setTimeout(()=>{}, 3000)"
"%NODE_EXE%" scripts\verify-deployment.mjs

echo [6/6] Mo Google Chrome (Profile Default tren DESKTOP-KLNUCK8)...
set "CHROME_PROFILE=Profile 1"
if /I "%COMPUTERNAME%"=="DESKTOP-KLNUCK8" set "CHROME_PROFILE=Default"
if exist "%ProgramFiles%\Google\Chrome\Application\chrome.exe" (
  start "" "%ProgramFiles%\Google\Chrome\Application\chrome.exe" --profile-directory="%CHROME_PROFILE%" "chrome://extensions/" "http://127.0.0.1:4337/" "https://www.pinterest.com/"
)

echo.
echo ======================================================================
echo   HOAN TAT BACKEND ^& SQLITE TREN %COMPUTERNAME%!
echo   Buoc cuoi trong cua so Chrome vua mo:
echo   1. Tai tab chrome://extensions/, bat "Developer mode"
echo   2. Bam "Load unpacked" va chon thu muc: %~dp0extension
echo   3. Chuyen sang tab Pinterest - thanh CAM PINTEREST (Right Dock) se hien ben phai!
echo   4. Nho bam "Pause all" tren Tauri RRUGC Scout Manager cu truoc khi bam CHAY.
echo ======================================================================
pause
