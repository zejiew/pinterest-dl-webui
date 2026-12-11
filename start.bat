@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 正在启动 Pinterest 预览与收藏夹下载器...
python run.py
pause
