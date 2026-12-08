"""配置加载：config.json 覆盖默认值，环境变量可覆盖敏感项。

用法：
    from config import CFG, abs_path
    model = abs_path(CFG["llm"]["model"])
"""
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.environ.get("VOICE_PET_CONFIG", os.path.join(HERE, "config.json"))

DEFAULTS = {
    # 项目根目录（相对路径以本文件所在目录为基准）
    "root": ".",
    "gpt_sovits_repo": "GPT-SoVITS-main",
    # 你自己的参考音（3~10 秒）和它对应的文字
    "ref_audio": "ref/reference.wav",
    "prompt_text": "这里是参考音里说的那句话。",
    "whisper_dir": "models/whisper-small",
    "out_dir": "out/chat",
    "llm": {
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "api_key": "",
        "api_key_env": "DEEPSEEK_API_KEY",
        "max_tokens": 200,
        "temperature": 0.8,
    },
    "persona": {
        "name": "小肥鱼",
        "text": (
            "你叫小肥鱼，是住在爸爸电脑屏幕里的小家伙，是爸爸养的乖女儿。"
            "你现在只能通过屏幕和爸爸说话。"
            "说话要自然、口语、简短，用一到两句话回答，最多 60 个字。"
            "知道就说，不知道就说不知道，不要编。"
        ),
    },
    "wake": {
        "phrases": ["小肥鱼", "小鱼"],
        "pinyin_target": ["xiao", "fei", "yu"],
    },
    "sleep_words": [
        "去玩吧", "你去玩", "出去玩", "没事了", "没事啦", "不用了", "不用啦",
        "休息吧", "歇着吧", "睡觉吧", "你可以走了", "先这样", "退下", "去吧",
    ],
    "hotkeys": {
        "wake": "alt_gr",
        "sleep": "ctrl_r",
    },
    "audio": {
        "output_device": "auto",
    },
    "tts": {
        "speed": 1.0,
        "temperature": 0.8,
        "top_k": 8,
        "seed": 42,
    },
    "obsidian": {
        "vault": "",
        "folder": "小肥鱼",
    },
    "hindsight": {
        "base_url": "http://127.0.0.1:9077",
        "bank": "",
    },
    "brain": {
        "port": 8768,
        "phase_lines": True,
    },
}


def _merge(base, over):
    for key, value in (over or {}).items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _merge(base[key], value)
        else:
            base[key] = value
    return base


def load_config(path=None):
    cfg = json.loads(json.dumps(DEFAULTS))
    target = path or CONFIG_PATH
    if os.path.exists(target):
        try:
            with open(target, "r", encoding="utf-8") as f:
                _merge(cfg, json.load(f))
        except Exception as e:
            print("配置读取失败（用默认值）：%s" % e, flush=True)
    # 环境变量覆盖 API key
    env_name = cfg["llm"].get("api_key_env") or "DEEPSEEK_API_KEY"
    if not cfg["llm"].get("api_key") and os.environ.get(env_name):
        cfg["llm"]["api_key"] = os.environ[env_name]
    return cfg


def abs_path(rel, cfg=None):
    """把配置里的相对路径按项目根目录展开。"""
    if not rel:
        return rel
    if os.path.isabs(rel):
        return rel
    if cfg is None:
        return os.path.join(HERE, rel)
    root = cfg.get("root") or "."
    base = root if os.path.isabs(root) else os.path.join(HERE, root)
    # 配置里写 "./xxx" 时视为项目根，而不是 root/root
    return os.path.normpath(os.path.join(base, rel))


CFG = load_config()
