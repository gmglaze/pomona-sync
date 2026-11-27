@echo off
rem Optional, when running from source: a Pomona shortcut on the Desktop and in the Start menu, plus "Pomona" in
rem Explorer's Send to menu (right-click an album folder > Send to > Pomona). Run once; delete the shortcuts to undo.
rem Run Pomona.bat once first, so the shortcuts can start the window with no console (Windows can then pin it).
setlocal
set "HERE=%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
 "$w = New-Object -ComObject WScript.Shell; $q = [char]34;" ^
 "$py = Join-Path $env:LOCALAPPDATA 'Pomona\venv\Scripts\pythonw.exe';" ^
 "foreach ($d in @([Environment]::GetFolderPath('Desktop'), (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'), (Join-Path $env:APPDATA 'Microsoft\Windows\SendTo'))) {" ^
 "  $s = $w.CreateShortcut((Join-Path $d 'Pomona.lnk'));" ^
 "  if (Test-Path $py) { $s.TargetPath = $py; $s.Arguments = $q + '%HERE%Pomona.pyw' + $q; $s.WindowStyle = 1 }" ^
 "  else { $s.TargetPath = '%HERE%Pomona.bat'; $s.Arguments = ''; $s.WindowStyle = 7 }" ^
 "  $s.WorkingDirectory = '%HERE%'; $s.IconLocation = '%HERE%pomona\ui\pomona.ico'; $s.Description = 'Load albums onto your iPod touch without iTunes'; $s.Save() }"
echo Shortcuts created: Desktop, Start menu, and Send to.
timeout /t 8 >nul
