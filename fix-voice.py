# -*- coding: utf-8 -*-
"""彻底清理语音看护和实例，然后只启动一个（反复杀几轮，防漏网）。"""
import os
import subprocess
import time

import psutil

ROOT = os.path.dirname(os.path.abspath(__file__))
LOG = os.path.join(ROOT, "fix-voice.log")


def note(msg):
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (time.strftime("%H:%M:%S"), msg))
    except Exception:
        pass


note("=== fix-voice start ===")

# 1) 反复杀看护（多轮，防止漏掉正在启动的）
for round_no in range(3):
    killed = []
    for p in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            nm = (p.info["name"] or "").lower()
            cl = " ".join(p.info["cmdline"] or [])
            if nm == "powershell.exe" and "watch-voice.ps1" in cl and "-File" in cl:
                p.kill()
                killed.append(p.info["pid"])
        except Exception:
            pass
    note("round %d watchdogs killed: %s" % (round_no + 1, killed))
    time.sleep(1.5)

# 2) 反复杀语音实例
for round_no in range(6):
    for p in psutil.process_iter(["pid", "cmdline"]):
        try:
            cl = p.info["cmdline"] or []
            if len(cl) > 1 and cl[-1].endswith("voice_chat.py"):
                p.kill()
        except Exception:
            pass
    time.sleep(1)
note("voices killed")

# 3) 清掉旧锁文件，启动唯一一个看护
for name in ("voice.lock",):
    try:
        os.remove(os.path.join(ROOT, name))
    except Exception:
        pass
time.sleep(1)

subprocess.Popen(["explorer.exe", os.path.join(os.path.dirname(os.path.abspath(__file__)), "start-watch.cmd")])
note("watchdog restarted")
time.sleep(3)

left_w = []
left_v = []
for p in psutil.process_iter(["pid", "name", "cmdline"]):
    try:
        nm = (p.info["name"] or "").lower()
        cl = " ".join(p.info["cmdline"] or [])
        if nm == "powershell.exe" and "watch-voice.ps1" in cl and "-File" in cl:
            left_w.append(p.info["pid"])
        if len(p.info["cmdline"] or []) > 1 and p.info["cmdline"][-1].endswith("voice_chat.py"):
            left_v.append(p.info["pid"])
    except Exception:
        pass
note("after fix: watchdogs=%s voice=%s" % (left_w, left_v))
note("=== done ===")
