@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" py -3 -m venv .venv
if errorlevel 1 goto failed
".venv\Scripts\python.exe" install_dependencies.py
if errorlevel 1 goto failed
if not exist "tools\ollama\ollama.exe" ".venv\Scripts\python.exe" install_ollama.py
if errorlevel 1 goto failed
".venv\Scripts\python.exe" -u ollama_runtime.py
if errorlevel 1 goto failed
echo Setup complete. Double-click Start Jarvis.cmd to open the assistant.
pause
exit /b 0
:failed
echo Setup did not complete. Check the error above and your internet connection.
echo No camera or microphone was started.
pause
exit /b 1
