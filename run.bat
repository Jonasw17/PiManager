@echo off
rem Starts the app without any console window. Windows will show the UAC prompt.
cd /d "%~dp0"
if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" main.py
) else (
    start "" pyw main.py
)
