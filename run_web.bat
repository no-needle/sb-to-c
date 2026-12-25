@echo off
cd /d "%~dp0"
python -m sb_migrate.web
if errorlevel 1 pause
