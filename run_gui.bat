@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 影刀应用迁移助手
python -m sb_migrate
if errorlevel 1 (
  echo.
  echo 启动失败，请确认已安装 Python 并加入 PATH。
  pause
)
