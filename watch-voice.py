"""Voice chat watchdog: keeps exactly one voice_chat.py alive.

Run with pythonw.exe so no console window ever appears. Registered at logon
via the HKCU Run key WhaleVoiceChat. Replaces the old PowerShell watchdog,
which leaked an empty console window when launched through wscript.

Behaviour matches watch-voice.ps1: restart after 3 s on a normal exit, back
off 20 s when the child dies within 15 s (bad config, missing DLL).
"""

import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
PY = os.path.join(ROOT, ".venv", "Scripts", "pythonw.exe")
SCRIPT = os.path.join(ROOT, "voice_chat.py")
LOG = os.path.join(ROOT, "watchdog.log")
LOCK = os.path.join(ROOT, "watchdog.lock")


def setup_env():
    os.environ["PYTHONPATH"] = os.path.join(ROOT, "stubs")
    os.environ["PYTHONIOENCODING"] = "utf-8"
    tmp = os.path.join(ROOT, "caches", "tmp")
    os.environ["TMP"] = tmp
    os.environ["TEMP"] = tmp
    os.environ["HF_HOME"] = os.path.join(ROOT, "caches", "hf")
    os.environ["HF_ENDPOINT"] = "https://hf-mirror.com"
    torch_lib = os.path.join(ROOT, ".venv", "Lib", "site-packages", "torch", "lib")
    os.environ["PATH"] = torch_lib + ";" + os.environ.get("PATH", "")


def note(msg):
    try:
        with open(LOG, "a", encoding="utf-8") as fh:
            fh.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
    except OSError:
        pass


def take_lock():
    """One watchdog per machine. Released by the OS when this process exits."""
    import msvcrt

    fh = open(LOCK, "w")
    try:
        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        fh.close()
        return None
    return fh


def main():
    setup_env()
    lock = take_lock()
    if lock is None:
        note("another watchdog is already running, exit")
        return 0

    note("watchdog start (pid %d)" % os.getpid())
    while True:
        started = time.time()
        note("launching voice_chat.py")
        try:
            child = subprocess.Popen(
                [PY, SCRIPT],
                cwd=ROOT,
                creationflags=subprocess.CREATE_NO_WINDOW,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
            )
        except OSError as exc:
            note("launch failed: %s" % exc)
            time.sleep(20)
            continue

        child.wait()
        ran = time.time() - started
        note("voice_chat.py exited (pid %d, ran %ds)" % (child.pid, int(ran)))
        time.sleep(20 if ran < 15 else 3)


if __name__ == "__main__":
    sys.exit(main())
