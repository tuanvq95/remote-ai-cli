@echo off
rem Double-click to set up the AI Server. Safe to run again.
title AI Server
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\install.ps1"
echo.
pause
