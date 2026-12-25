@echo off
cd /d "%~dp0"
python -m license_server.server
if errorlevel 1 pause
