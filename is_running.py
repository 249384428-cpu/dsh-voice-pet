"""判断语音助手是否已经在跑（给 voice-chat.cmd 防重复启动用）。

退出码 0 = 已经在跑；1 = 没在跑。
TTS 内部会派生一个 uv-python 的同类命令行子进程，必须排除，否则永远判「在跑」。
"""
import sys

try:
    import psutil
except Exception:
    sys.exit(1)

count = 0
for proc in psutil.process_iter(["cmdline"]):
    try:
        cmd = proc.info["cmdline"] or []
        if len(cmd) > 1 and cmd[-1].endswith("voice_chat.py") and "uv-python" not in cmd[0]:
            count += 1
    except Exception:
        pass

sys.exit(0 if count else 1)
