@echo off
rem Double-click to open the manager window of the AI Server.
if not exist "%~dp0.venv\Scripts\pythonw.exe" (
  echo AI Server is not set up yet. Double-click setup.cmd first.
  pause
  exit /b 1
)
set "MANAGER=%~dp0.venv\Scripts\ai-server-manager.exe"
if not exist "%MANAGER%" powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\build-manager.ps1" >nul 2>&1
if exist "%MANAGER%" (
  start "" /d "%~dp0." "%MANAGER%"
) else (
  start "" /d "%~dp0." "%~dp0.venv\Scripts\pythonw.exe" -m remote_ai_cli.manager_window
)
