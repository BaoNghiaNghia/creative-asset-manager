@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title CAM Pinterest Spy - Server Supervisor (Port 4337)

set "NODE_EXE="
for /d %%D in ("D:\CodeLocalEnv\node-v24*-win-x64") do if exist "%%~fD\node.exe" set "NODE_EXE=%%~fD\node.exe"
if not defined NODE_EXE (
  for /d %%D in ("C:\Program Files\nodejs") do if exist "%%~fD\node.exe" set "NODE_EXE=%%~fD\node.exe"
)
if not defined NODE_EXE set "NODE_EXE=node"

if not exist "extension\icons\icon128.png" (
  "%NODE_EXE%" scripts\build-icons.mjs
)

echo ==============================================================
echo   CAM PINTEREST SPY - LOCAL SQLITE ^& MULTI-LANE RELAY
echo   Dashboard / Diagnostics : http://127.0.0.1:4337/
echo   Unpacked Extension Path : %~dp0extension
echo ==============================================================
"%NODE_EXE%" scripts\server-supervisor.mjs
if errorlevel 1 pause
