@echo off
REM Build Promenthus from cmd.exe without hitting PowerShell script execution policy.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\build.ps1"
exit /b %ERRORLEVEL%
