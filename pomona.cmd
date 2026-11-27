@echo off
rem Pomona command line (from source). Examples:
rem   pomona status
rem   pomona list --attention
rem   pomona preview "C:\Users\you\Music\Some Album"
rem   pomona send "C:\Users\you\Music\Some Album" --yes
rem   pomona audit "C:\Users\you\Music" --recursive
rem Run Pomona.bat once first to create the environment.
setlocal
set "PYTHONPATH=%~dp0"
"%LOCALAPPDATA%\Pomona\venv\Scripts\python.exe" -m pomona %*
