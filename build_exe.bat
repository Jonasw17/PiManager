@echo off
rem Builds dist\PiManager\PiManager.exe (no Python needed to run it afterwards).
setlocal
cd /d "%~dp0"

set "PY=py -3"
%PY% --version >nul 2>&1 || set "PY=python"

if not exist ".venv\Scripts\python.exe" (
    echo Creating virtual environment...
    %PY% -m venv .venv || goto :fail
)

echo Installing PyInstaller...
".venv\Scripts\python.exe" -m pip install --upgrade pip pyinstaller || goto :fail

echo Building...
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean --windowed --uac-admin --name PiManager main.py || goto :fail

xcopy /E /I /Y remote "dist\PiManager\remote" >nul
if not exist "dist\PiManager\config" xcopy /E /I /Y config "dist\PiManager\config" >nul
copy /Y env.example "dist\PiManager\env.example" >nul
copy /Y README.md "dist\PiManager\README.md" >nul

echo.
echo Done. Run dist\PiManager\PiManager.exe
echo Keep the whole PiManager folder together. Your .env is created next to the exe.
pause
exit /b 0

:fail
echo.
echo Build failed. Scroll up to see why.
pause
exit /b 1
