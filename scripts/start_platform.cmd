@echo off
rem Double-click to start the Spyne GTM platform (frontend and backend together).
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start_platform.ps1" %*
