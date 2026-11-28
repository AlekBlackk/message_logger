@echo off
title Telegram Message Logger
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\open-panel.ps1"
if errorlevel 1 pause
