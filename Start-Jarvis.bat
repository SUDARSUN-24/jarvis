@echo off
rem Starts Jarvis with no console window. Logs go to data\jarvis.log
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
  echo Jarvis isn't installed yet. Run setup.ps1 first.
  pause
  exit /b 1
)
start "" ".venv\Scripts\pythonw.exe" -m jarvis
