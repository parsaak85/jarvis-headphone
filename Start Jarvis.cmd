@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Run Install Jarvis.cmd first.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" assistant.py
if errorlevel 1 pause
