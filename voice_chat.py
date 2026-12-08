"""语音交互（免唤醒词版）

不用先喊唤醒词：常驻监听，检测到有人说话（能量 + silero VAD 双重确认）就直接录，
说完停 0.9 秒自动结束 → whisper 识别 → 模型回答 → 用克隆音色说出来 + 桌宠旁边弹气泡。

想喊「小肥鱼」也行，她照样会接，只是不再需要先喊。

用法：
  python voice_chat.py                  # 麦克风
  python voice_chat.py --simulate x.wav # 音频文件模拟
"""
import json
import difflib
import os
import random
import queue
import re
import subprocess
import sys
import time
import urllib.request
import wave
import winsound

import logging

# ctranslate2 是直接 LoadLibrary("cublas64_12.dll") 的，torch 自带那份在
# site-packages\torch\lib，不在 PATH 里。不注册的话第一次识别就报
# "Library cublas64_12.dll is not found"，进程直接退出（表现为喊了没反应）。
_TORCH_LIB = os.path.join(os.path.dirname(os.__file__), "site-packages", "torch", "lib")
if os.path.isdir(_TORCH_LIB):
    try:
        os.add_dll_directory(_TORCH_LIB)
    except OSError:
        pass

import numpy as np
import sounddevice as sd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from config import CFG, abs_path  # noqa: E402

logging.getLogger("faster_whisper").setLevel(logging.WARNING)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from wake_match import wake_candidate, wake_confirmed  # noqa: E402

ROOT = abs_path(CFG["root"], CFG)
REPO = abs_path(CFG["gpt_sovits_repo"], CFG)
for sub in ("GPT_SoVITS/AR", "tools", "GPT_SoVITS/f5_tts", "GPT_SoVITS/BigVGAN", "GPT_SoVITS/eres2net", "GPT_SoVITS", "tools/AP_BWE_main", ""):
    p = os.path.join(REPO, sub.replace("/", os.sep)) if sub else REPO
    if p not in sys.path:
        sys.path.insert(0, p)

try:
    import fast_langdetect

    fast_langdetect.detect = lambda text, **kw: [{"lang": "zh", "score": 1.0}]
except Exception:
    pass

PRE = os.path.join(REPO, "GPT_SoVITS", "pretrained_models")
REF = abs_path(CFG["ref_audio"], CFG)
PROMPT = CFG["prompt_text"]
WHISPER_DIR = abs_path(CFG["whisper_dir"], CFG)
OUT = abs_path(CFG["out_dir"], CFG)
os.makedirs(OUT, exist_ok=True)

SR = 16000
BLOCK = 4000           # 0.25 秒一块
BUFFER_SEC = 2.0       # 监听时保留最近 2 秒，触发后连这段一起送去识别
PEEK_SEC = 1.2         # 每次 VAD 只看最近 1.2 秒，反应快
MIN_SPEECH = 0.25      # VAD 判定"有人说话"的最短时长
SILENCE_STOP = 0.6     # 说完后静音多久算一句结束
MAX_UTTER = 15.0       # 一句话最长录 15 秒

PERSONA = CFG["persona"]["text"]


def read_key():
    key = CFG["llm"].get("api_key") or ""
    if key:
        return key
    raise RuntimeError("没有 API key：在 config.json 里填 llm.api_key，或设置环境变量 %s"
                       % (CFG["llm"].get("api_key_env") or "DEEPSEEK_API_KEY"))


TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_system_status",
            "description": "查询这台电脑的 CPU、内存占用，以及最占内存的进程",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_dsh_status",
            "description": "查询 DeepSeek Harness 现在在干什么（空闲、思考、用工具、等审批等）",
            "parameters": {"type": "object", "properties": {}},
        },
    },
]


def tool_get_system_status(_args=None):
    try:
        import psutil

        cpu = psutil.cpu_percent(interval=0.4)
        mem = psutil.virtual_memory()
        procs = []
        for p in psutil.process_iter(["name", "memory_info"]):
            try:
                procs.append((p.info["memory_info"].rss, p.info["name"]))
            except Exception:
                continue
        procs.sort(reverse=True)
        top = "、".join("%s %.0fMB" % (n, r / 1048576.0) for r, n in procs[:3] if n)
        return "CPU %.0f%%，内存 %.0f%%（已用 %.1f/%.1f GB）。占内存最多：%s" % (
            cpu, mem.percent, mem.used / 1073741824.0, mem.total / 1073741824.0, top)
    except Exception as e:
        return "查系统状态失败：%s" % e


def tool_get_dsh_status(_args=None):
    port = _find_dsh_port()
    if port is None:
        return "DSH 没在运行"
    try:
        req = urllib.request.Request("http://127.0.0.1:%d/api/live2d-pet/events" % port)
        with urllib.request.urlopen(req, timeout=3) as r:
            raw = r.readline().decode("utf-8", "ignore").strip()
        if raw.startswith("data:"):
            raw = raw[5:].strip()
        payload = json.loads(raw)
        phase = payload.get("phase", "idle")
        names = {
            "idle": "空闲", "thinking": "在思考", "tool": "在用工具",
            "waiting": "在等你处理", "asking": "在问你事情", "helper": "在叫帮手",
            "queued": "有消息在排队", "done": "刚做完一轮", "failed": "出错了",
        }
        return "DSH 现在：%s" % names.get(phase, phase)
    except Exception:
        return "查不到 DSH 状态"


_TOOL_IMPL = {
    "get_system_status": tool_get_system_status,
    "get_dsh_status": tool_get_dsh_status,
}


def _llm_call(msgs, max_tokens=260, temperature=0.7, tools=None):
    key = read_key()
    body = {
        "model": CFG["llm"]["model"],
        "messages": msgs,
        "temperature": temperature,
        "max_tokens": CFG["llm"].get("max_tokens", 200),
        "max_tokens": max_tokens,
    }
    if tools:
        body["tools"] = tools
        body["tool_choice"] = "auto"
    req = urllib.request.Request(
        CFG["llm"]["base_url"].rstrip("/") + "/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=45) as r:
        return json.loads(r.read().decode())["choices"][0]["message"]


def ask_llm_with_tools(user_text, history, max_tokens=200):
    """带工具的回答：模型需要就调工具，最多来回 2 轮。"""
    msgs = [{"role": "system", "content": PERSONA + "\n" + _now_context()}]
    msgs += history[-6:]
    msgs.append({"role": "user", "content": user_text})
    for _ in range(3):
        try:
            msg = _llm_call(msgs, max_tokens=max_tokens, tools=TOOLS)
        except Exception as e:
            print("  llm call fail: %s" % e, flush=True)
            return ""
        calls = msg.get("tool_calls") or []
        if not calls:
            return (msg.get("content") or "").strip()
        msgs.append({"role": "assistant", "content": msg.get("content") or "", "tool_calls": calls})
        for call in calls:
            name = (call.get("function") or {}).get("name", "")
            fn = _TOOL_IMPL.get(name)
            try:
                result = fn() if fn else "没有这个工具"
            except Exception as e:
                result = "工具执行失败：%s" % e
            print("  TOOL %s -> %s" % (name, result), flush=True)
            msgs.append({"role": "tool", "tool_call_id": call.get("id", ""), "content": result})
    return ""


OBSIDIAN_VAULT = CFG["obsidian"].get("vault") or ""
OBSIDIAN_PET_DIR = os.path.join(OBSIDIAN_VAULT, CFG["obsidian"].get("folder", "小肥鱼")) if OBSIDIAN_VAULT else ""
OBSIDIAN_DIARY_DIR = os.path.join(OBSIDIAN_PET_DIR, "日记")
OBSIDIAN_MEMORY_MD = os.path.join(OBSIDIAN_PET_DIR, "记忆.md")


def _ensure_obsidian_dirs():
    try:
        os.makedirs(OBSIDIAN_DIARY_DIR, exist_ok=True)
        readme = os.path.join(OBSIDIAN_PET_DIR, "README.md")
        if not os.path.exists(readme):
            with open(readme, "w", encoding="utf-8") as f:
                f.write(
                    "# 小肥鱼的文件夹\n\n"
                    "这是桌宠小肥鱼自己用的地方。\n\n"
                    "- `日记/`：每天一篇，记当天和爸爸聊了什么\n"
                    "- `记忆.md`：她记得的事（最近对话的索引）\n\n"
                    "由 `D:\\voice-lab\\voice_chat.py` 自动写入，可以自己翻看，改坏了也没关系。\n"
                )
        return True
    except Exception as e:
        print("  obsidian dir fail: %s" % e, flush=True)
        return False


def append_diary(user_text, her_text):
    """把这一轮对话写进当天的日记（每天一个新文件）。"""
    import datetime

    if not _ensure_obsidian_dirs():
        return
    now = datetime.datetime.now()
    path = os.path.join(OBSIDIAN_DIARY_DIR, now.strftime("%Y-%m-%d") + ".md")
    fresh = not os.path.exists(path)
    try:
        with open(path, "a", encoding="utf-8") as f:
            if fresh:
                week = "一二三四五六日"[now.weekday()]
                f.write("# %s 星期%s 小肥鱼的日记\n\n" % (now.strftime("%Y-%m-%d"), week))
            f.write("## %s\n\n" % now.strftime("%H:%M"))
            f.write("- 爸爸：%s\n" % user_text)
            f.write("- 我：%s\n\n" % her_text)
    except Exception as e:
        print("  diary write fail: %s" % e, flush=True)


AI_DIARY_HOUR = 22          # 晚上 10 点之后才写"她自己"的日记
AI_DIARY_MARK = "<!-- ai-diary -->"
_last_ai_diary = [""]


def maybe_write_ai_diary(force=False):
    """读当天流水，让她自由发挥写一篇日记（每天一次）。休眠时调用，不打断对话。"""
    import datetime

    now = datetime.datetime.now()
    today = now.strftime("%Y-%m-%d")
    if not force and now.hour < AI_DIARY_HOUR:
        return
    if _last_ai_diary[0] == today:
        return
    if not _ensure_obsidian_dirs():
        return
    path = os.path.join(OBSIDIAN_DIARY_DIR, today + ".md")
    try:
        content = ""
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                content = f.read()
        if AI_DIARY_MARK in content:
            _last_ai_diary[0] = today
            return
        if len(content.strip()) < 20:
            return          # 今天没聊什么，不硬写
        prompt = (
            "下面是你今天和爸爸的对话记录（流水）。请写今天的日记："
            "用第一人称、200~300 字、口语化、自由发挥，可以写你的感受和小情绪，"
            "不要罗列对话，不要写标题，直接写正文。\n\n" + content[-2500:]
        )
        msg = _llm_call(
            [{"role": "system", "content": PERSONA + "\n" + _now_context()},
             {"role": "user", "content": prompt}],
            max_tokens=600,
            temperature=0.9,
        )
        diary = (msg.get("content") or "").strip()
        if not diary:
            return
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n---\n\n## %s 我自己写的日记\n\n%s\n\n%s\n" % (
                now.strftime("%H:%M"), diary, AI_DIARY_MARK))
        _last_ai_diary[0] = today
        print("  (日记写好了：%s)" % path, flush=True)
        show_bubble("今天的日记写好咯，放在 Obsidian 里啦", 6, "happy")
    except Exception as e:
        print("  ai diary fail: %s" % e, flush=True)


def sync_memory_md(history):
    """把最近聊过的内容镜像一份到 Obsidian 的 记忆.md，方便翻。"""
    try:
        _ensure_obsidian_dirs()
        lines = ["# 小肥鱼的记忆", "", "最近聊过的（最新在最后）：", ""]
        for item in history[-16:]:
            role = "爸爸" if item.get("role") == "user" else "我"
            lines.append("- %s：%s" % (role, item.get("content", "")))
        lines.append("")
        with open(OBSIDIAN_MEMORY_MD, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))
    except Exception as e:
        print("  memory md fail: %s" % e, flush=True)


def _now_context():
    """每次对话前把当前时间和日期告诉她，不然她只能瞎猜（之前问几点答成十点）。"""
    import datetime

    now = datetime.datetime.now()
    week = "一二三四五六日"[now.weekday()]
    return "【当前时间】%s 星期%s %02d:%02d" % (
        now.strftime("%Y年%m月%d日"), week, now.hour, now.minute)


def ask_llm(user_text, history, max_tokens=200, temperature=0.8):
    key = read_key()
    msgs = [{"role": "system", "content": PERSONA + "\n" + _now_context()}]
    msgs += history[-4:]
    msgs.append({"role": "user", "content": user_text})
    body = json.dumps({
        "model": CFG["llm"]["model"],
        "messages": msgs,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }).encode()
    req = urllib.request.Request(
        CFG["llm"]["base_url"].rstrip("/") + "/chat/completions",
        data=body,
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=40) as r:
        return json.loads(r.read().decode())["choices"][0]["message"]["content"].strip()


def ask_llm_retry(text, history, tries=3):
    for i in range(tries):
        try:
            r = ask_llm(text, history, max_tokens=200 + i * 120, temperature=0.8 - i * 0.1)
            if r:
                return r
        except Exception as e:
            print(f"  llm try{i+1} fail: {e}", flush=True)
        time.sleep(0.3)
    return ""


def _emotion_of(text):
    """从她的回答里粗判一个情绪，给桌宠切表情用。"""
    t = text or ""
    if any(k in t for k in ("嘿嘿", "哈哈", "开心", "好耶", "呀", "~", "～")):
        return "happy"
    if any(k in t for k in ("累", "难过", "哭", "对不起", "呜呜", "抱抱")):
        return "sad"
    if any(k in t for k in ("哼", "生气", "讨厌")):
        return "angry"
    if any(k in t for k in ("?", "？", "咦", "怎么")):
        return "confused"
    return ""



MEM_FILE = os.path.join(ROOT, "memory.json")
PROACTIVE_AFTER = 45 * 60      # 用户静默这么久之后，她可能主动搭话
PROACTIVE_COOLDOWN = 60 * 60   # 两次主动搭话至少隔这么久


def load_memory():
    try:
        with open(MEM_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_memory(history, last_active):
    try:
        with open(MEM_FILE, "w", encoding="utf-8") as f:
            json.dump({"turns": history[-16:], "last_active": last_active}, f, ensure_ascii=False)
    except Exception:
        pass


def speak(tts, text, turn, mic=None):
    """用克隆音色说一句话（整句合成完再播，稳定优先）。"""
    chunks, sr = [], 32000
    for sr_i, a in tts.run({
        "text": text, "text_lang": "zh", "ref_audio_path": REF,
        "prompt_text": PROMPT, "prompt_lang": "zh",
        "top_k": 8, "top_p": 1.0, "temperature": 0.8,
        "text_split_method": "cut5", "batch_size": 1,
        "speed_factor": 1.0, "return_fragment": False, "seed": 42,
    }):
        sr = sr_i
        chunks.append(np.asarray(a, dtype=np.float32))
    if not chunks:
        return
    audio_out = np.concatenate(chunks)
    peak = float(np.max(np.abs(audio_out))) or 1.0
    audio_out = audio_out / peak * 0.9
    if turn > 0:
        try:
            with wave.open(os.path.join(OUT, "reply-%03d.wav" % turn), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(sr)
                w.writeframes((np.clip(audio_out, -1, 1) * 32767).astype("<i2").tobytes())
        except Exception:
            pass
    # 播放前先关麦：输入流和输出流同时开会抢音频设备，sd.wait 会阻塞十几秒
    if mic is not None:
        try:
            mic.close()
        except Exception:
            pass
    try:
        sd.play(audio_out, sr)
        sd.wait()
    finally:
        if mic is not None:
            try:
                mic.open()
                time.sleep(0.15)
                mic.clear()
            except Exception:
                pass


def proactive_line():
    h = time.localtime().tm_hour
    if 6 <= h < 11:
        pool = ["早呀，今天想做点什么？", "早上好，昨晚睡得还好吗？"]
    elif 11 <= h < 14:
        pool = ["中午啦，吃饭了吗？", "先吃点东西再忙吧"]
    elif 14 <= h < 18:
        pool = ["下午容易犯困，起来走两步嘛", "喝口水吧，我陪着你"]
    elif 18 <= h < 23:
        pool = ["忙一天了，早点收工吧", "晚上好，今天辛苦啦"]
    else:
        pool = ["这么晚还没睡呀？", "夜深了，眼睛要休息一下哦"]
    return random.choice(pool)


_dsh_port = None


def _probe(port, timeout=0.25):
    try:
        r = urllib.request.urlopen("http://127.0.0.1:%d/api/live2d-pet/catalog" % port, timeout=timeout)
        return r.status == 200
    except Exception:
        return False


def _find_dsh_port():
    """找 DSH 的 Web 端口（它每次启动会变），用来调桌宠的说话接口。"""
    global _dsh_port
    if _dsh_port is not None:
        return _dsh_port
    for port in (60678, 3080):
        if _probe(port):
            _dsh_port = port
            return port
    try:
        import psutil

        cands = set()
        for c in psutil.net_connections(kind="inet"):
            try:
                if c.status == "LISTEN" and c.laddr and c.laddr.port:
                    cands.add(int(c.laddr.port))
            except Exception:
                continue
        for port in sorted(cands):
            if port in (60678, 3080):
                continue
            if _probe(port, 0.2):
                _dsh_port = port
                return port
    except Exception:
        pass
    return None


def beep():
    try:
        winsound.Beep(880, 110)
        winsound.Beep(1320, 110)
    except Exception:
        pass


def send_act(text, emotion="", motion=""):
    """让桌宠演一套：台词 + 表情 + 动作（大脑决定，插件执行）。"""
    port = _find_dsh_port()
    if port is None:
        return False
    try:
        data = json.dumps(
            {"text": text or "", "emotion": emotion or "", "motion": motion or ""},
            ensure_ascii=False,
        ).encode()
        req = urllib.request.Request(
            "http://127.0.0.1:%d/api/live2d-pet/act" % port,
            data=data,
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=1.5) as r:
            return r.status == 200
    except Exception:
        return False


OUTPUT_DEVICE = [None]


def _pick_output_device():
    """挑一个真能出声的设备：优先 Realtek 扬声器，避开显示器 HDMI / 声音映射器。"""
    try:
        devices = sd.query_devices()
        want = CFG.get("audio", {}).get("output_device", "auto")
        if isinstance(want, int):
            OUTPUT_DEVICE[0] = want
            return
        for key_ok, key_bad in (("扬声器", "HAP"), ("Speakers", "HAP")):
            for idx, d in enumerate(devices):
                if d.get("max_output_channels", 0) <= 0:
                    continue
                name = d.get("name", "")
                if "Realtek" in name and key_ok in name and key_bad not in name:
                    OUTPUT_DEVICE[0] = idx
                    print("  输出设备：%s (#%d)" % (name, idx), flush=True)
                    return
        for idx, d in enumerate(devices):
            if d.get("max_output_channels", 0) <= 0:
                continue
            name = d.get("name", "")
            if any(bad in name for bad in ("NVIDIA", "DELL", "HDMI", "Microsoft 声音映射器", "主声音")):
                continue
            OUTPUT_DEVICE[0] = idx
            print("  输出设备：%s (#%d)" % (name, idx), flush=True)
            return
    except Exception as e:
        print("  选择输出设备失败：%s" % e, flush=True)


def _play(audio, sr):
    import time as _t

    dev = OUTPUT_DEVICE[0]
    t0 = _t.time()
    try:
        if dev is not None:
            try:
                info = sd.query_devices(dev)
                dname = info.get("name", "?")
            except Exception:
                dname = "?"
            print("  [play] device=%s(#%s) sr=%d len=%.1fs" % (dname, dev, sr, len(audio) / float(sr)),
                  flush=True)
            sd.play(audio, sr, device=dev)
        else:
            print("  [play] default device sr=%d len=%.1fs" % (sr, len(audio) / float(sr)), flush=True)
            sd.play(audio, sr)
        sd.wait()
        print("  [play] done in %.2fs" % (_t.time() - t0), flush=True)
    except Exception as e:
        print("  [play] FAIL: %s" % e, flush=True)


def set_voice_state(state):
    """告诉桌宠：她在听 / 在说 / 没在对话。桌宠据此决定要不要把互动让出来。"""
    port = _find_dsh_port()
    if port is None:
        return
    try:
        data = json.dumps({"state": state}, ensure_ascii=False).encode()
        req = urllib.request.Request(
            "http://127.0.0.1:%d/api/live2d-pet/state" % port,
            data=data,
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=1.2) as r:
            r.read()
    except Exception:
        pass


def show_bubble(text, secs=7, emotion=""):
    """让她用自己那个原生的白底对话框说话；接口不通才退回独立小气泡。"""
    global _dsh_port
    port = _find_dsh_port()
    if port is not None:
        try:
            data = json.dumps({"text": text}, ensure_ascii=False).encode()
            req = urllib.request.Request(
                "http://127.0.0.1:%d/api/live2d-pet/say" % port,
                data=data,
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=1.5) as r:
                if r.status == 200:
                    return
        except Exception:
            _dsh_port = None
    try:
        subprocess.Popen([sys.executable, os.path.join(ROOT, "bubble.py"), text, str(secs)],
                         cwd=ROOT, creationflags=0x00000008)
    except Exception as e:
        print("  bubble fail:", e, flush=True)


# whisper 在纯噪音/静音上的惯用幻觉（中文 small 模型特别爱吐字幕组套话）。
_HALLUCINATIONS = (
    "字幕", "請多多指教", "谢谢观看", "謝謝觀看", "感谢观看",
    "中文字幕", "订阅", "Thanks for watching", "請訂閱",
)


def _is_hallucination(text):
    t = text or ""
    return any(h in t for h in _HALLUCINATIONS)


def _zh_len(text):
    return len(re.findall(r"[\u4e00-\u9fff]", text or ""))


class Chunks:
    def __init__(self, simulate=None):
        self.simulate = simulate
        self.q = queue.Queue()
        self.stream = None
        self.pending = None
        if simulate:
            with wave.open(simulate, "rb") as w:
                sr = w.getframerate()
                raw = w.readframes(w.getnframes())
            audio = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
            if sr != SR:
                n = int(len(audio) * SR / sr)
                audio = np.interp(np.linspace(0, len(audio) - 1, n), np.arange(len(audio)), audio)
            pcm = (np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes()
            self.pending = [pcm[i:i + BLOCK * 2] for i in range(0, len(pcm), BLOCK * 2)]
            print(f"  simulate: {simulate} ({len(audio)/SR:.1f}s)", flush=True)

    def open(self):
        """按需开麦（休眠时完全不开，省资源）。"""
        if self.simulate or self.stream is not None:
            return
        def cb(indata, frames, time_info, status):
            self.q.put(bytes(indata))
        self.stream = sd.RawInputStream(samplerate=SR, blocksize=BLOCK, dtype="int16",
                                        channels=1, callback=cb)
        self.stream.start()

    def close(self):
        if self.stream is not None:
            try:
                self.stream.stop()
                self.stream.close()
            except Exception:
                pass
            self.stream = None
        self.clear()

    def is_open(self):
        return self.stream is not None

    def __enter__(self):
        self.open()
        return self

    def __exit__(self, *a):
        self.close()

    def get(self):
        if self.simulate:
            if self.pending:
                chunk = self.pending.pop(0)
                time.sleep(BLOCK / SR)     # 按实时速度喂，模拟真实麦克风
                return chunk
            time.sleep(BLOCK / SR)
            return b"\x00" * (BLOCK * 2)
        return self.q.get()

    def clear(self):
        """丢掉积压的音频：她说话时麦克风会拾到扬声器，不清掉就会自问自答。"""
        if self.simulate:
            return
        while True:
            try:
                self.q.get_nowait()
            except queue.Empty:
                break


class _Tee:
    def __init__(self, *streams):
        self.streams = streams

    def write(self, s):
        for st in self.streams:
            try:
                st.write(s)
                st.flush()
            except Exception:
                pass

    def flush(self):
        for st in self.streams:
            try:
                st.flush()
            except Exception:
                pass


def _setup_log():
    """控制台照常显示，同时把同一份输出追加进 logs-live.txt。"""
    path = os.path.join(ROOT, "logs-live.txt")
    try:
        if os.path.exists(path) and os.path.getsize(path) > 4 * 1024 * 1024:
            os.replace(path, path + ".1")
        f = open(path, "a", encoding="utf-8", errors="replace", buffering=1)
    except Exception:
        return
    out = getattr(sys, "__stdout__", None)
    err = getattr(sys, "__stderr__", None)
    sys.stdout = _Tee(*([out] if out else []) + [f])
    sys.stderr = _Tee(*([err] if err else []) + [f])


def _dsh_running():
    """DSH 没开的时候她完全不工作。"""
    try:
        import psutil

        for p in psutil.process_iter(["name"]):
            try:
                if p.info["name"] and "DeepSeek Harness" in p.info["name"]:
                    return True
            except Exception:
                continue
    except Exception:
        return True
    return False


# 听到这些话就自己休眠（意思相近都算）
_SLEEP_WORDS = tuple(CFG["sleep_words"])

SLEEP_IDLE_SEC = 120.0  # 对话里这么久没说话，自动回休眠（2 分钟）


VOICE_LOCK_PORT = 8769
_LOCK_SOCK = [None]


def _acquire_single_instance():
    """只允许一个语音实例：占住 127.0.0.1:8769，抢不到就退出（端口绑定是原子的）。"""
    try:
        import socket

        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 0)
        sock.bind(("127.0.0.1", VOICE_LOCK_PORT))
        sock.listen(1)
        _LOCK_SOCK[0] = sock
        return True
    except OSError:
        print("  已有语音实例在跑（锁端口被占），这个退出", flush=True)
        return False
    except Exception:
        return True


def main():
    _setup_log()
    if not _acquire_single_instance():
        return
    simulate = sys.argv[sys.argv.index("--simulate") + 1] if "--simulate" in sys.argv else None

    import threading

    from pynput import keyboard

    print("加载克隆模型…", flush=True)
    from GPT_SoVITS.TTS_infer_pack.TTS import TTS, TTS_Config
    cfg = TTS_Config({"custom": {
        "device": "cuda", "is_half": True, "version": "v2",
        "t2s_weights_path": os.path.join(PRE, "gsv-v2final-pretrained", "s1bert25hz-5kh-longer-epoch=12-step=369668.ckpt"),
        "vits_weights_path": os.path.join(PRE, "gsv-v2final-pretrained", "s2G2333k.pth"),
        "bert_base_path": os.path.join(PRE, "chinese-roberta-wwm-ext-large"),
        "cnhuhbert_base_path": os.path.join(PRE, "chinese-hubert-base"),
    }})
    tts = TTS(cfg)
    tts.init_t2s_weights(cfg.t2s_weights_path)
    tts.init_vits_weights(cfg.vits_weights_path)

    print("加载语音识别…", flush=True)
    from faster_whisper import WhisperModel
    from faster_whisper.vad import VadOptions, get_speech_timestamps
    whisper = WhisperModel(WHISPER_DIR, device="cuda", compute_type="float16")

    vad_opts = VadOptions(threshold=0.45, min_speech_duration_ms=200,
                          min_silence_duration_ms=250, speech_pad_ms=60)

    # ---------- 全局快捷键：右 Alt 按住才听唤醒词 ----------
    pressed = threading.Event()

    sleep_now = threading.Event()

    def _on_press(key):
        try:
            if key == getattr(keyboard.Key, CFG["hotkeys"]["wake"], keyboard.Key.alt_gr):
                pressed.set()
            elif key == getattr(keyboard.Key, CFG["hotkeys"]["sleep"], keyboard.Key.ctrl_r):
                sleep_now.set()
        except Exception:
            pass

    def _on_release(key):
        try:
            if key == getattr(keyboard.Key, CFG["hotkeys"]["wake"], keyboard.Key.alt_gr):
                pressed.clear()
        except Exception:
            pass

    listener = keyboard.Listener(on_press=_on_press, on_release=_on_release)
    listener.start()

    print("\n=== 休眠中：按住右 Alt 喊「小肥鱼」；对话中说「去玩吧」或按右 Ctrl 休眠 ===\n", flush=True)

    # 桌宠的互动（点击/摸头/摸尾巴）交给"大脑"现场生成反应
    try:
        import react_server

        react_server.configure(
            llm_call=_llm_call,
            persona=PERSONA,
            now_context=_now_context,
            load_memory=load_memory,
            show_bubble=show_bubble,
            send_act=send_act,
            diary_dir=OBSIDIAN_DIARY_DIR,
            log=lambda *a, **k: print(*a, flush=True),
        )
        react_server.start()
    except Exception as e:
        print("  brain server fail: %s" % e, flush=True)

    _pick_output_device()
    mic = Chunks(simulate)
    history = list(load_memory().get("turns") or [])[-8:]
    last_active = time.time()
    turn = 0
    last_reply = ""
    buf_blocks = int(BUFFER_SEC * SR / BLOCK)
    peek_blocks = int(PEEK_SEC * SR / BLOCK)

    try:
        while True:
            # ---------------- 休眠 ----------------
            mic.close()
            set_voice_state("idle")
            print("  (休眠)", flush=True)
            while True:
                if not _dsh_running():
                    time.sleep(2.0)
                    continue
                maybe_write_ai_diary()
                if pressed.wait(timeout=1.0):
                    break

            # ---------------- 按住右 Alt：只听唤醒词 ----------------
            mic.open()
            time.sleep(0.25)          # 让麦克风先出几块数据
            print("  (待唤醒) 说「小肥鱼」…", flush=True)
            woke = False
            rolling = []
            acc = 0.0
            quiet = 0.0
            while pressed.is_set():
                if sleep_now.is_set():
                    sleep_now.clear()
                    print("  (右 Ctrl：取消唤醒)", flush=True)
                    break
                data = mic.get()
                arr = np.frombuffer(data, dtype="<i2")
                rolling.append(arr)
                if len(rolling) > buf_blocks:
                    rolling = rolling[-buf_blocks:]
                level = float(np.sqrt((arr.astype(np.float32) ** 2).mean())) / 32768.0
                if level < 0.02:
                    quiet += BLOCK / SR
                else:
                    quiet = 0.0
                acc += BLOCK / SR
                if acc < 0.4:
                    continue
                acc = 0.0
                window = np.concatenate(rolling[-peek_blocks:]).astype(np.float32) / 32768.0
                try:
                    spans = get_speech_timestamps(window, vad_opts, sampling_rate=SR)
                    speech = sum((t["end"] - t["start"]) for t in spans) / SR
                except Exception:
                    speech = 0.0
                if speech < 0.2:
                    continue
                segs, _ = whisper.transcribe(window, language="zh", beam_size=5, vad_filter=False)
                heard = "".join(s.text for s in segs).strip()
                if not heard:
                    continue
                print("  heard=%r" % heard, flush=True)
                if _is_hallucination(heard):
                    continue
                if wake_confirmed(heard) or wake_candidate(heard, max_dist=1):
                    print("  WAKE-OK %r" % heard, flush=True)
                    woke = True
                    break
            if not woke:
                print("  (松开了，还没喊到唤醒词，继续休眠)", flush=True)
                continue

            # ---------------- 对话 ----------------
            # 先测一下环境底噪，定这次对话的说话门限（本机底噪 0.03~0.05）
            levels = []
            for _ in range(4):
                probe = np.frombuffer(mic.get(), dtype="<i2").astype(np.float32) / 32768.0
                levels.append(float(np.sqrt((probe ** 2).mean())))
            dialogue_gate = max(0.02, min(min(levels) * 1.8, 0.09))
            print("  (说话门限 %.3f)" % dialogue_gate, flush=True)
            # 唤醒提示：不再用提示音，直接用她自己的对话框冒一句
            set_voice_state("listening")
            show_bubble("我在呢，爸爸你说", 4, "happy")
            time.sleep(0.25)
            mic.clear()
            print("  (对话中) 说「没事了，你去玩吧」结束\n", flush=True)
            last_active = time.time()
            say_bye = False

            while True:
                # 等一句话
                buf = []
                triggered = False
                while not triggered:
                    if sleep_now.is_set():
                        sleep_now.clear()
                        print("  (右 Ctrl：马上休眠)", flush=True)
                        say_bye = True
                        break
                    if time.time() - last_active > SLEEP_IDLE_SEC:
                        print("  (太久没说话，休眠)", flush=True)
                        say_bye = True
                        break
                    data = mic.get()
                    arr = np.frombuffer(data, dtype="<i2")
                    buf.append(arr)
                    if len(buf) > buf_blocks:
                        buf = buf[-buf_blocks:]
                    if len(buf) < 3:
                        continue
                    window = np.concatenate(buf[-peek_blocks:]).astype(np.float32) / 32768.0
                    lv = float(np.sqrt((window ** 2).mean()))
                    if lv < dialogue_gate:
                        continue
                    try:
                        spans = get_speech_timestamps(window, vad_opts, sampling_rate=SR)
                        speech = sum((t["end"] - t["start"]) for t in spans) / SR
                    except Exception:
                        speech = 0.0
                    if speech >= MIN_SPEECH:
                        triggered = True
                if say_bye:
                    break

                frames = list(buf)
                silent = 0.0
                total = len(frames) * BLOCK / SR
                while total < MAX_UTTER:
                    data = mic.get()
                    a = np.frombuffer(data, dtype="<i2")
                    frames.append(a)
                    total += BLOCK / SR
                    lv = float(np.sqrt((a.astype(np.float32) ** 2).mean())) / 32768.0
                    if lv > dialogue_gate:
                        silent = 0.0
                    else:
                        silent += BLOCK / SR
                        if silent >= SILENCE_STOP:
                            break
                audio = np.concatenate(frames).astype(np.float32) / 32768.0
                if len(audio) < 0.6 * SR:
                    continue

                t0 = time.time()
                segs, _ = whisper.transcribe(audio, language="zh", beam_size=5, vad_filter=True)
                text = "".join(s.text for s in segs).strip()
                if not text or _is_hallucination(text) or _zh_len(text) < 2:
                    continue
                if last_reply and difflib.SequenceMatcher(None, text, last_reply).ratio() > 0.45:
                    continue
                t_rec_end = time.time()
                print("  YOU: " + text, flush=True)
                last_active = time.time()

                if any(w in text for w in _SLEEP_WORDS):
                    print("  (她说去玩吧 → 休眠)", flush=True)
                    show_bubble("好呀，那我去玩啦，需要我就按住右 Alt 喊我", 6, "happy")
                    try:
                        speak(tts, "好呀，那我去玩啦", 0)
                    except Exception:
                        pass
                    say_bye = True
                    break

                t_llm0 = time.time()
                reply = ask_llm_with_tools(text, history) or ask_llm_retry(text, history)
                t_llm = time.time() - t_llm0
                if not reply:
                    continue
                print("  HER: " + reply, flush=True)
                last_reply = reply
                history += [{"role": "user", "content": text}, {"role": "assistant", "content": reply}]
                show_bubble(reply, 7, _emotion_of(reply))
                turn += 1
                set_voice_state("talking")
                t_tts0 = time.time()
                try:
                    speak(tts, reply, turn, mic)
                except Exception as e:
                    print("  speak fail:", e, flush=True)
                set_voice_state("listening")
                print("  [timing] rec=%.2fs llm=%.2fs tts=%.2fs total=%.2fs" % (
                    t_rec_end - t0, t_llm, time.time() - t_tts0, time.time() - t0), flush=True)
                save_memory(history, time.time())
                append_diary(text, reply)
                sync_memory_md(history)
                time.sleep(0.3)
                mic.clear()

            if say_bye:
                maybe_write_ai_diary()
                continue
    except KeyboardInterrupt:
        pass
    finally:
        try:
            mic.close()
        except Exception:
            pass
        try:
            listener.stop()
        except Exception:
            pass


if __name__ == "__main__":
    main()
