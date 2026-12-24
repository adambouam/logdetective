@echo off
rem Double-click this file on Windows to install logdetective.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
set RESULT=%ERRORLEVEL%
if not defined LOGDETECTIVE_NO_PAUSE pause
exit /b %RESULT%
