@echo off
cd /d "%~dp0"
.buildenv\Scripts\python.exe -m desktop.build
if errorlevel 1 pause
