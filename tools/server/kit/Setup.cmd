@echo off
rem Pomona scan service setup: double-click this on the home server.
rem Windows asks for an administrator's yes, then the setup runs in a window of its own and says what it did.
rem It runs tools\server\setup_scan_service.ps1 with -Kit: Read me first.html says what that does.
set "POMONA_KIT=%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "$s = Join-Path $env:POMONA_KIT 'tools\server\setup_scan_service.ps1'; Start-Process powershell.exe -Verb RunAs -ArgumentList ('-NoProfile -ExecutionPolicy Bypass -NoExit -File \"{0}\" -Kit' -f $s)"
