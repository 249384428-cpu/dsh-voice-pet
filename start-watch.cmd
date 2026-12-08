@echo off
rem 启动看护进程（崩了自动重启）。由 explorer 或计划任务拉起可以脱离父进程。
cd /d "%~dp0"
start "" /b ".venv\Scripts\pythonw.exe" "watch-voice.py"
