@echo off
rem Installs SimpleAVR: Python environment (.venv), packages, Desktop and Start menu entry.
rem   install.bat [--no-shortcut] [--no-pause]
setlocal
cd /d "%~dp0"
set "SHORTCUT=1"
set "PAUSE_AT_END=1"
:args
if "%~1"=="" goto python
if /i "%~1"=="--no-shortcut" set "SHORTCUT="
if /i "%~1"=="--no-pause" set "PAUSE_AT_END="
shift
goto args

:python
set "PY="
set "CHECK=import sys; sys.exit(sys.version_info < (3, 9))"
py -3 -c "%CHECK%" >nul 2>&1 && set "PY=py -3"
if not defined PY python -c "%CHECK%" >nul 2>&1 && set "PY=python"
if not defined PY (
    echo [error] Python 3.9 or newer was not found.
    echo         Install it from https://www.python.org/downloads/ ^(tick "Add python.exe to PATH"^)
    goto failed
)

%PY% -u build.py --venv
if errorlevel 1 goto failed
if defined SHORTCUT (
    %PY% -u build.py --shortcut
    if errorlevel 1 goto failed
)

set "AVRGCC="
where avr-gcc >nul 2>&1 && set "AVRGCC=1"
for %%D in ("%ProgramFiles(x86)%\Atmel\Studio\7.0" "%ProgramFiles%\Atmel\Studio\7.0" "%ProgramFiles(x86)%\Microchip\Studio\7.0" "%ProgramFiles%\Microchip\Studio\7.0") do if exist "%%~D\toolchain" set "AVRGCC=1"
if not defined AVRGCC (
    echo [note] No avr-gcc found. To build programs, install Microchip Studio ^(or another
    echo        AVR toolchain^) and, if needed, set its folder in SimpleAVR's settings.
)
echo.
echo SimpleAVR is installed. Start it from the Desktop icon or with run.bat.
if defined PAUSE_AT_END pause
exit /b 0

:failed
echo.
echo [error] The installation did not finish.
if defined PAUSE_AT_END pause
exit /b 1
