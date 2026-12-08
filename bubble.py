"""贴在她旁边的小气泡，用来显示她说的话。用法：python bubble.py "文本" [秒数]

外观和桌宠插件自带的气泡一致（白底、圆角、浅蓝描边、小尾巴），位置贴着她头顶。
"""
import json
import os
import sys
import tkinter as tk

text = sys.argv[1] if len(sys.argv) > 1 else "……"
secs = float(sys.argv[2]) if len(sys.argv) > 2 else 6.0

FONT = ("Microsoft YaHei", 12)
PET_WINDOW_TITLE = "DSH 桌宠"
MAX_CHARS = 14
BG_KEY = "#0e1520"          # 用来抠透明的键控色
BUBBLE_BG = "#fafdff"
BUBBLE_LINE = "#cfe0f5"
TEXT_FG = "#1d2a3a"
TAIL_H = 12

# 手动换行
lines = []
line = ""
for ch in text:
    line += ch
    if len(line) >= MAX_CHARS:
        lines.append(line)
        line = ""
if line:
    lines.append(line)
body = "\n".join(lines) or "……"

root = tk.Tk()
root.overrideredirect(True)
root.attributes("-topmost", True)
root.configure(bg=BG_KEY)
try:
    root.attributes("-transparentcolor", BG_KEY)
except Exception:
    pass

import tkinter.font as tkfont

fobj = tkfont.Font(family="Microsoft YaHei", size=12)
tw = max(fobj.measure(l) for l in lines) if lines else 60
th = fobj.metrics("linespace") * max(1, len(lines))

pad_x, pad_y = 18, 13
bw = max(120, tw + pad_x * 2)
bh = th + pad_y * 2
cw, ch = bw, bh + TAIL_H
root.geometry(f"{cw}x{ch}+0+0")

canvas = tk.Canvas(root, width=cw, height=ch, bg=BG_KEY, highlightthickness=0)
canvas.pack()


def round_rect(x1, y1, x2, y2, r, **kw):
    pts = [
        x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r,
        x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2,
        x1, y2, x1, y2 - r, x1, y1 + r, x1, y1,
    ]
    return canvas.create_polygon(pts, smooth=True, **kw)


# 阴影
round_rect(3, 4, bw - 1, bh - 1, 18, fill="#e3ecf7", outline="")
# 气泡主体
round_rect(1, 1, bw - 3, bh - 3, 18, fill=BUBBLE_BG, outline=BUBBLE_LINE, width=1)
# 左下小尾巴
tx = max(28, bw * 0.28)
canvas.create_polygon(tx, bh - 6, tx + 16, bh - 6, tx + 2, bh + TAIL_H, fill=BUBBLE_BG, outline=BUBBLE_BG)
canvas.create_line(tx, bh - 3, tx + 2, bh + TAIL_H, fill=BUBBLE_LINE)
canvas.create_line(tx + 16, bh - 3, tx + 2, bh + TAIL_H, fill=BUBBLE_LINE)
canvas.create_text(pad_x, pad_y, text=body, font=FONT, fill=TEXT_FG, anchor="nw", justify="left")

# 位置：贴桌面端桌宠的头顶
sw = root.winfo_screenwidth()
sh = root.winfo_screenheight()
px = py = pw = ph = 0.0
try:
    home = os.environ.get("DSH_HOME", "")
    if not home:
        raise RuntimeError("no DSH_HOME")
    with open(os.path.join(home, "pet-window.json"), "r", encoding="utf-8") as f:
        j = json.load(f)
    px, py = float(j.get("x", 0)), float(j.get("y", 0))
    pw, ph = float(j.get("width", 0)), float(j.get("height", 0))
except Exception:
    pass

# 直接查桌面端窗口的真实位置，跟着她走（不再依赖 pet-window.json 的过期坐标）
def _find_pet_rect():
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _cb(hwnd, _lparam):
        try:
            if user32.IsWindowVisible(hwnd):
                n = user32.GetWindowTextLengthW(hwnd)
                if n > 0:
                    buf = ctypes.create_unicode_buffer(n + 1)
                    user32.GetWindowTextW(hwnd, buf, n + 1)
                    if buf.value == PET_WINDOW_TITLE:
                        found.append(hwnd)
        except Exception:
            pass
        return True

    try:
        user32.EnumWindows(_cb, 0)
    except Exception:
        return None
    if not found:
        return None
    rect = wintypes.RECT()
    try:
        user32.GetWindowRect(found[0], ctypes.byref(rect))
    except Exception:
        return None
    return rect.left, rect.top, rect.right, rect.bottom


_pet = _find_pet_rect()
if _pet is not None:
    # 她画在窗口右下角：窗口右边内缩约 190、底边内缩约 180 的地方
    right, bottom = _pet[2], _pet[3]
    x = right - 190 - cw
    y = bottom - 180 - ch - 150
else:
    x = sw - cw - 210
    y = sh - ch - 300

x = min(max(8, x), sw - cw - 8)
y = min(max(8, y), sh - ch - 8)
root.geometry(f"{cw}x{ch}+{x}+{y}")

root.after(int(secs * 1000), root.destroy)
root.mainloop()



