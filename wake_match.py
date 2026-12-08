"""唤醒词匹配：Vosk 听错也没关系，按拼音近似 + whisper 复核。"""
import os
import re
import sys

from pypinyin import lazy_pinyin

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from config import CFG  # noqa: E402

TARGET = list(CFG["wake"]["pinyin_target"])


def _lev(a, b):
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def pinyin_seq(text):
    t = re.sub(r"[\s,，。.!！?？、~]", "", text or "")
    out = []
    for chunk in lazy_pinyin(t):
        # lazy_pinyin 对非汉字返回原样，过滤掉
        if re.fullmatch(r"[a-z]+", chunk):
            out.append(chunk)
    return out


def wake_candidate(text, max_dist=1):
    """拼音里任意连续三段与 xiao-fei-yu 距离不超过 max_dist 就算候选。"""
    seq = pinyin_seq(text)
    for i in range(0, max(0, len(seq) - 2)):
        if _lev(seq[i:i + 3], TARGET) <= max_dist:
            return True
    # 只听到两个字（xiao yu）也算：实际喊「小肥鱼」常被吃掉中间那个字
    for i in range(0, max(0, len(seq) - 1)):
        if _lev(seq[i:i + 2], TARGET[:2]) <= max_dist:
            return True
    return False


def wake_confirmed(text):
    """whisper 复核：要求出现「小肥」「肥鱼」这类字面（whisper 常吐繁体，两种都认）。"""
    t = re.sub(r"[\s,，。.!！?？、]", "", text or "")
    return any(k in t for k in ("小肥", "肥鱼", "肥魚", "小飞鱼", "小飛魚"))


if __name__ == "__main__":
    samples = ["小黑 与 啊", "小飞 约 你 干 吗", "小金鱼 啊", "近日 娘", "你好 金鱼",
               "肥腴 啊", "小飞 你 在 吗", "帮我看看这个", "今天天气不错", "小肥鱼"]
    for s in samples:
        print(f"{s!r:24} 候选={wake_candidate(s)}  复核={wake_confirmed(s)}")
