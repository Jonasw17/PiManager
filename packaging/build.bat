@echo off
rem Builds dist\PiManager\PiManager.exe and, if Inno Setup 6 is installed, dist\PiManager-Setup-<version>.exe.
rem Run from anywhere: build.bat changes to the project folder itself.
setlocal
cd /d "%~dp0.."

rem A running PiManager.exe locks its files in dist\PiManager, and the build would stop halfway.
tasklist /FI "IMAGENAME eq PiManager.exe" 2>nul | "%SystemRoot%\System32\find.exe" /I "PiManager.exe" >nul && (
    echo PiManager.exe is running. Close it first, then run build.bat again.
    goto :error
)

set PY=.venv\Scripts\python.exe
if not exist "%PY%" (
    echo Creating .venv ...
    py -3 -m venv .venv || goto :error
)
"%PY%" -m pip install --quiet --upgrade pyinstaller || goto :error

rem A venv made by Python 3.13.0 cannot find Tcl/Tk by itself, and PyInstaller then leaves tkinter out
rem ("tkinter installation is broken"). Point Tcl/Tk at the base Python install.
for /f "delims=" %%i in ('call "%PY%" -c "import sys; print(sys.base_prefix)"') do set "PYBASE=%%i"
if not defined TCL_LIBRARY for /d %%D in ("%PYBASE%\tcl\tcl8.*" "%PYBASE%\tcl\tcl9.*") do set "TCL_LIBRARY=%%~fD"
if not defined TK_LIBRARY for /d %%D in ("%PYBASE%\tcl\tk8.*" "%PYBASE%\tcl\tk9.*") do set "TK_LIBRARY=%%~fD"
"%PY%" -c "import tkinter; tkinter.Tcl()" || (echo tkinter does not work in %PY%. & goto :error)

"%PY%" -m PyInstaller --noconfirm --clean --distpath dist --workpath build packaging\PiManager.spec || goto :error
echo.
rem The build folder only holds PyInstaller's intermediate files (its PiManager.exe there does not run).
rmdir /s /q build 2>nul
echo Built: dist\PiManager\PiManager.exe

set ISCC=
for %%P in ("%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" "%ProgramFiles%\Inno Setup 6\ISCC.exe" "%LocalAppData%\Programs\Inno Setup 6\ISCC.exe") do (
    if exist %%P set ISCC=%%P
)
if defined ISCC (
    rem Compile into build\installer first and move the finished file into dist\ afterwards. Started while
    rem Inno Setup is still writing it, a half-written setup locks the file, the rest is never written and
    rem the setup then says "The setup files are corrupted".
    rmdir /s /q build\installer 2>nul
    %ISCC% /Q /O"build\installer" packaging\installer.iss || goto :error
    for %%F in (build\installer\*.exe) do (
        move /y "%%F" dist\ >nul || (
            echo Could not replace dist\%%~nxF. Close the setup if it is still open, then run build.bat again.
            goto :error
        )
        echo Built: dist\%%~nxF
    )
    rmdir /s /q build 2>nul
) else (
    echo Inno Setup 6 not found: skipped the installer. Install it with: winget install JRSoftware.InnoSetup
)
exit /b 0

:error
echo Build failed.
exit /b 1
