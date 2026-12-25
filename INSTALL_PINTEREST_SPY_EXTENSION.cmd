@echo off
setlocal EnableExtensions
title Install CAM Pinterest Spy Extension (D:\CAM Pinterest Spy)
set "SRC=%~dp0apps\cam-pinterest-spy"
set "DST=D:\CAM Pinterest Spy"
if not exist "%SRC%\SETUP_DESKTOP_KLNUCK8.cmd" (
  echo [ERROR] Missing %SRC%\SETUP_DESKTOP_KLNUCK8.cmd
  pause
  exit /b 1
)
if not exist "%DST%" mkdir "%DST%"
robocopy "%SRC%" "%DST%" /E /XD data handoff node_modules .git /NFL /NDL /NJH /NJS /NP >nul
call "%DST%\SETUP_DESKTOP_KLNUCK8.cmd"
