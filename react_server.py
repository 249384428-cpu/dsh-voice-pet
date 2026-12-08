# -*- coding: utf-8 -*-
"""小肥鱼的"大脑"：接收桌宠的互动事件（点击/摸头/摸尾巴），
结合最近聊天、她自己的日记、Hindsight 记忆，现场生成反应（一句话 + 表情），
再通过桌宠的 /say 接口显示。

这样她的互动就不是固定词库里抽的了。
"""
import json
import os
import sys
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from config import CFG  # noqa: E402

PORT = CFG.get("brain", {}).get("port", 8768)
HS_BANK = CFG.get("hindsight", {}).get("bank") or ""
HS_BASE = CFG.get("hindsight", {}).get("base_url") or "http://127.0.0.1:9077"

_DEPS = {}


def configure(**kwargs):
    _DEPS.update(kwargs)


def _read_recent_diary(limit_chars=800):
    try:
        diary_dir = _DEPS.get("diary_dir")
        if not diary_dir or not os.path.isdir(diary_dir):
            return ""
        files = sorted(
            (os.path.join(diary_dir, f) for f in os.listdir(diary_dir) if f.endswith(".md")),
            reverse=True,
        )
        if not files:
            return ""
        text = ""
        for path in files[:2]:
            with open(path, "r", encoding="utf-8") as f:
                text += f.read()
        return text[-limit_chars:]
    except Exception:
        return ""


def _hindsight_recall(query, limit=3):
    if not HS_BANK:
        return ""
    try:
        body = json.dumps({"query": query, "limit": limit}).encode()
        req = urllib.request.Request(
            "%s/v1/default/banks/%s/memories/recall" % (HS_BASE, HS_BANK),
            data=body,
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=12) as r:
            data = json.loads(r.read().decode())
        items = data.get("results") or []
        texts = [str(it.get("text", ""))[:200] for it in items if it.get("text")]
        return "\n".join("- " + t for t in texts)
    except Exception:
        return ""


def _context_block():
    parts = []
    try:
        load_memory = _DEPS.get("load_memory")
        turns = (load_memory() or {}).get("turns") or []
        recent = turns[-6:]
        if recent:
            lines = []
            for t in recent:
                who = "爸爸" if t.get("role") == "user" else "我"
                lines.append("%s：%s" % (who, t.get("content", "")))
            parts.append("最近聊天：\n" + "\n".join(lines))
    except Exception:
        pass
    diary = _read_recent_diary()
    if diary:
        parts.append("我最近的日记：\n" + diary)
    hs = _hindsight_recall("小肥鱼 爸爸 电脑 桌宠")
    if hs:
        parts.append("我记住的事：\n" + hs)
    return "\n\n".join(parts)


MOTIONS = ["Idle", "Hammer", "BubbleGum", "SprayWater", "OpenCase", "Selfie", "SelfieQuick", "Ketchup"]

PHASE_NAMES = {
    "thinking": "你正在想事情",
    "tool": "你正在用工具干活",
    "waiting": "你在等爸爸处理点东西",
    "asking": "你正在问爸爸一个问题",
    "helper": "你在叫帮手",
    "queued": "爸爸的消息在排队",
    "done": "你刚忙完一轮",
    "failed": "你刚才出错了",
}

_KIND_TEXT = {
    "click": "爸爸点了点你的身体",
    "head": "爸爸摸了摸你的头",
    "tail": "爸爸摸了摸你的尾巴",
    "poke": "爸爸轻轻戳了你一下",
}


def generate_reaction(kind="click"):
    llm_call = _DEPS.get("llm_call")
    persona = _DEPS.get("persona", "")
    now_ctx = _DEPS.get("now_context")
    if llm_call is None:
        return None
    ctx = _context_block()
    what = _KIND_TEXT.get(kind, _KIND_TEXT["click"])
    prompt = (
        "%s。结合下面的上下文，用你的口吻说一句自然的反应（20 字以内，可撒娇、可吐槽一点点），"
        "再挑一个合适的表情和一个动作。只输出 JSON："
        "{\"text\":\"...\",\"emotion\":\"happy|shy|sad|angry|confused|excited|love|none\","
        "\"motion\":\"Idle|Hammer|BubbleGum|SprayWater|OpenCase|Selfie|SelfieQuick|Ketchup\"}\n\n"
        "%s" % (what, ctx)
    )
    try:
        msg = llm_call(
            [{"role": "system", "content": persona + "\n" + (now_ctx() if now_ctx else "")},
             {"role": "user", "content": prompt}],
            max_tokens=220,
            temperature=0.9,
        )
        raw = (msg.get("content") or "").strip()
        if raw.startswith("```"):
            raw = raw.strip("`")
            if raw.startswith("json"):
                raw = raw[4:]
        start = raw.find("{")
        end = raw.rfind("}")
        data = json.loads(raw[start:end + 1]) if start >= 0 and end > start else {}
        text = (data.get("text") or "").strip()
        emotion = (data.get("emotion") or "").strip()
        motion = (data.get("motion") or "").strip()
        if not text:
            return None
        if motion not in MOTIONS:
            motion = ""
        return {"text": text, "emotion": emotion if emotion != "none" else "", "motion": motion}
    except Exception as e:
        _DEPS.get("log", print)("  react generate fail: %s" % e)
        return None


def generate_phase_line(phase):
    """会话相位（思考/用工具/完成…）时让她说一句，而不是念预设台词。"""
    llm_call = _DEPS.get("llm_call")
    persona = _DEPS.get("persona", "")
    now_ctx = _DEPS.get("now_context")
    if llm_call is None:
        return None
    name = PHASE_NAMES.get(phase)
    if not name:
        return None
    ctx = _context_block()
    prompt = (
        "情境：%s。用你的口吻说一句很短的话（15 字以内），可以嘟囔、可以加油、可以撒娇，"
        "再挑一个表情和一个动作。只输出 JSON："
        "{\"text\":\"...\",\"emotion\":\"happy|shy|sad|angry|confused|excited|love|none\","
        "\"motion\":\"Idle|Hammer|BubbleGum|SprayWater|OpenCase|Selfie|SelfieQuick|Ketchup\"}\n\n%s"
        % (name, ctx)
    )
    try:
        msg = llm_call(
            [{"role": "system", "content": persona + "\n" + (now_ctx() if now_ctx else "")},
             {"role": "user", "content": prompt}],
            max_tokens=200,
            temperature=0.9,
        )
        raw = (msg.get("content") or "").strip()
        if raw.startswith("```"):
            raw = raw.strip("`")
            if raw.startswith("json"):
                raw = raw[4:]
        start = raw.find("{")
        end = raw.rfind("}")
        data = json.loads(raw[start:end + 1]) if start >= 0 and end > start else {}
        text = (data.get("text") or "").strip()
        if not text:
            return None
        motion = (data.get("motion") or "").strip()
        if motion not in MOTIONS:
            motion = ""
        emotion = (data.get("emotion") or "").strip()
        return {
            "text": text,
            "emotion": emotion if emotion != "none" else "",
            "motion": motion,
        }
    except Exception as e:
        _DEPS.get("log", print)("  phase generate fail: %s" % e)
        return None


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "POST, GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def _json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self._cors()
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.end_headers()

    def do_GET(self):
        if self.path.startswith("/ping"):
            self._json(200, {"ok": True, "brain": "xiaofeiyu"})
        else:
            self._json(404, {"ok": False})

    def do_POST(self):
        if self.path.startswith("/phase"):
            try:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length > 0 else b"{}"
                data = json.loads(raw or b"{}")
            except Exception:
                data = {}
            phase = data.get("phase") or ""

            def work_phase():
                log = _DEPS.get("log", print)
                try:
                    result = generate_phase_line(phase)
                except Exception as e:
                    log("  [phase] exception: %s" % e)
                    return
                log("  [phase] %s -> %s" % (phase, result))
                if not result:
                    return
                try:
                    send_act = _DEPS.get("send_act")
                    if send_act:
                        send_act(result["text"], result.get("emotion", ""), result.get("motion", ""))
                except Exception as e:
                    log("  [phase] send fail: %s" % e)

            threading.Thread(target=work_phase, daemon=True).start()
            self._json(200, {"ok": True, "phase": phase})
            return
        if not self.path.startswith("/react"):
            self._json(404, {"ok": False})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length > 0 else b"{}"
            data = json.loads(raw or b"{}")
        except Exception:
            data = {}
        kind = data.get("kind") or "click"

        def work():
            log = _DEPS.get("log", print)
            try:
                result = generate_reaction(kind)
            except Exception as e:
                log("  [react] generate exception: %s" % e)
                return
            log("  [react] %s -> %s" % (kind, result))
            if not result:
                return
            try:
                send_act = _DEPS.get("send_act")
                if send_act:
                    send_act(result["text"], result.get("emotion", ""), result.get("motion", ""))
                    log("  [react] act sent")
                else:
                    show_bubble = _DEPS.get("show_bubble")
                    if show_bubble:
                        show_bubble(result["text"], 6, result.get("emotion", ""))
                        log("  [react] bubble sent")
            except Exception as e:
                log("  [react] show fail: %s" % e)

        threading.Thread(target=work, daemon=True).start()
        self._json(200, {"ok": True, "kind": kind})


def start():
    server = ThreadingHTTPServer(("127.0.0.1", PORT), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    _DEPS.get("log", print)("  (大脑服务已开：http://127.0.0.1:%d)" % PORT, flush=True)
    return server
