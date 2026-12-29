@echo off
REM Build and start Promenthus from cmd.exe without hitting PowerShell execution policy.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\dev.ps1"
exit /b %ERRORLEVEL%
