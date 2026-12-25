@echo off
setlocal EnableExtensions
cd /d "%~dp0"
set "NODE_EXE="
for /d %%D in ("D:\CodeLocalEnv\node-v24*-win-x64") do if exist "%%~fD\node.exe" set "NODE_EXE=%%~fD\node.exe"
if not defined NODE_EXE set "NODE_EXE=node"

"%NODE_EXE%" scripts\verify-deployment.mjs
if errorlevel 1 pause
