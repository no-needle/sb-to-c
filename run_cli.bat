@echo off
chcp 65001 >nul
cd /d "%~dp0"
python -m sb_migrate %*
if errorlevel 1 pause
