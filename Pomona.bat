@echo off
setlocal
rem Pomona from source. Double-click to open, or drop album folders onto this file (or its shortcut).
rem The first run creates a private Python environment in %LOCALAPPDATA%\Pomona\venv (a few minutes, once).
set "HERE=%~dp0"
set "DATA=%LOCALAPPDATA%\Pomona"
set "VENV=%DATA%\venv"
if not exist "%DATA%" mkdir "%DATA%"
if exist "%VENV%\Scripts\pythonw.exe" goto :check
set "PYL="
where py >nul 2>&1 && set "PYL=py -3"
if not defined PYL where python >nul 2>&1 && set "PYL=python"
if not defined PYL goto :nopython
%PYL% -c "import sys; sys.exit(sys.version_info < (3, 12))" >nul 2>&1 || goto :nopython
echo First run: setting up Pomona's Python environment (once, a few minutes)...
%PYL% -m venv "%VENV%" || goto :failed
:check
"%VENV%\Scripts\python.exe" -c "import pymobiledevice3, mutagen, PIL, webview" >nul 2>&1
if not errorlevel 1 goto :run
echo Installing the components Pomona needs...
"%VENV%\Scripts\python.exe" -m pip install --upgrade pip > "%DATA%\install_log.txt" 2>&1
"%VENV%\Scripts\python.exe" -m pip install -r "%HERE%requirements.txt" >> "%DATA%\install_log.txt" 2>&1 || goto :failed
:run
start "" "%VENV%\Scripts\pythonw.exe" "%HERE%Pomona.pyw" %*
exit /b 0
:nopython
echo Pomona needs Python 3.12 or newer to run from source: https://www.python.org/downloads/windows/
echo (Or use the installer from the Releases page, which needs nothing else.)
pause
exit /b 1
:failed
echo Setup did not finish; see %DATA%\install_log.txt
pause
exit /b 1
