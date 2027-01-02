@echo off
rem Double-click to open the manager window of the AI Server.
if not exist "%~dp0.venv\Scripts\pythonw.exe" (
  echo AI Server is not set up yet. Double-click setup.cmd first.
  pause
  exit /b 1
)
start "" /d "%~dp0." "%~dp0.venv\Scripts\pythonw.exe" -m remote_ai_cli.manager_window
