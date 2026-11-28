@echo off
powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File "%~dp0tools\open-panel.ps1"
exit /b %ERRORLEVEL%
