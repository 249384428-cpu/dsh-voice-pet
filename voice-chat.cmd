@echo off
chcp 65001 >nul
title dsh-voice-pet
cd /d "%~dp0"

if not exist "config.json" (
  echo [缺少 config.json]
  echo 先把 config.example.json 复制成 config.json 并改成你自己的配置。
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo [缺少虚拟环境] 先运行：
  echo   python -m venv .venv
  echo   .venv\Scripts\pip install -r requirements.txt
  pause
  exit /b 1
)

.venv\Scripts\python.exe voice_chat.py
echo.
echo 程序退出了。按任意键关闭。
pause >nul
