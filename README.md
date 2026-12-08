# dsh-voice-pet

![桌宠效果：她拿着平板，头顶气泡在说话](docs/screenshot.png)

给 [DeepSeek Harness](https://github.com/deepseek-ai) 的 Live2D 桌宠插件
[`dsh-pet-live2d`](https://github.com/A8Chann/dsh-pet-live2d) 加一套**语音对话 + AI 驱动互动**。

装好之后，你的桌宠可以：

- **按住快捷键喊一声就说话**，不用点按钮
- 用**你自己的音色**回答（GPT-SoVITS 声音克隆，本地跑）
- 回答时文字显示在她自己的对话框里
- 你**点她、摸头、摸尾巴**时，台词、表情、动作由 AI 现场生成，不是固定词库
- 记住最近聊过什么，每晚自己写日记到 Obsidian（可选）
- 说一句「去玩吧」或按快捷键就休眠，麦克风完全关闭

> 这个仓库只放**代码**。声音、模型、素材、聊天记录都不在里面，需要你自己准备。

---

## 功能一览

| 模块 | 说明 |
|---|---|
| `voice_chat.py` | 语音主程序：休眠 ↔ 唤醒 ↔ 对话、克隆音色合成、记忆、日记 |
| `react_server.py` | "大脑"服务（`127.0.0.1:8768`）：接收桌宠的互动事件，生成台词 + 表情 + 动作 |
| `bubble.py` | 贴在桌宠头顶的气泡窗口（备用显示方式） |
| `wake_match.py` | 唤醒词判定，支持字面匹配 + 拼音近似（听歪了也能认） |
| `config.py` | 配置加载（`config.json` 覆盖默认值） |
| `watch-voice.py` / `fix-voice.py` / `is_running.py` | 看护、清理、单实例检测 |

---

## 前置条件

| 需要 | 说明 |
|---|---|
| Windows 10/11 | 用到 Win32 窗口和音频设备 |
| NVIDIA 显卡 | whisper 和 GPT-SoVITS 都要 CUDA（6 GB 显存以上） |
| DeepSeek Harness + `dsh-pet-live2d` | 桌宠本体，本项目负责让它会说话 |
| [GPT-SoVITS](https://github.com/RVC-Boss/GPT-SoVITS) | 声音克隆，需要自己部署 |
| faster-whisper 模型 | 语音识别，推荐 `small` |
| 一段 3~10 秒的参考音 | 用谁的声音就录谁的，要和文字对应 |

---

## 安装

### 1. 准备目录

```
dsh-voice-pet/
├─ GPT-SoVITS-main/        ← 自己 clone 或解压，按上游文档装好依赖和权重
├─ models/whisper-small/   ← faster-whisper 模型
├─ ref/reference.wav       ← 你的参考音（3~10 秒、单声道、16k 以上）
└─ config.json             ← 从 config.example.json 复制后改
```

### 2. 装 Python 依赖

```bash
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
# GPT-SoVITS 自己的依赖按它的文档装
```

### 3. 写配置

```bash
copy config.example.json config.json
```

必填项：

| 字段 | 说明 |
|---|---|
| `llm.base_url` / `llm.model` / `llm.api_key` | 你的模型接口（OpenAI 兼容即可） |
| `ref_audio` / `prompt_text` | 参考音路径 和 它说的那句话 |
| `persona.text` | 她的性格设定，想怎么设都行 |
| `wake.phrases` | 唤醒词列表 |
| `hotkeys.wake` / `hotkeys.sleep` | 快捷键名（`pynput` 的 Key 名，如 `alt_gr`、`ctrl_r`、`f9`） |
| `obsidian.vault` | 想写日记就填 vault 路径，留空则不写 |
| `hindsight.bank` | 有 Hindsight 记忆服务就填 bank 名，留空则跳过 |

### 4. 启动

```bash
.venv\Scripts\python voice_chat.py
```

或者用 `watch-voice.py` 做看护（崩了自动重启）：

```bash
.venv\Scripts\python watch-voice.py
```

---

## 使用

| 操作 | 效果 |
|---|---|
| **按住唤醒键**（默认右 Alt） | 开麦，等你喊唤醒词 |
| 喊「小肥鱼」/「小鱼」 | 气泡提示「我在呢」，进入对话 |
| 正常说话 | 她识别 → 模型回答 → 克隆音色播出来 |
| 说「去玩吧」「没事了」等 | 她应一声后休眠 |
| **按休眠键**（默认右 Ctrl） | 立刻关麦休眠 |
| 对话中 2 分钟没声音 | 自动休眠 |
| DSH 没启动 | 完全不工作 |

休眠时**麦克风完全关闭**，不录音也不占 GPU。

---

## 和桌宠对接

本项目的"大脑"服务监听 `127.0.0.1:8768`：

```
POST /react  {"kind": "click" | "head" | "tail"}   ← 点她/摸头/摸尾巴
POST /phase  {"phase": "thinking" | "tool" | ...}  ← 会话相位
```

它生成 `{text, emotion, motion}`，通过 DSH 插件的
`/api/live2d-pet/act` 接口显示成台词 + 表情 + 动作。

如果插件没开，语音对话本身仍然可用，只是互动反应走 `bubble.py` 的独立气泡。

> 让插件支持 `/say`、`/act`、`/state` 的补丁不在本仓库里（那是上游 MIT 代码的修改），
> 需要的话看 `docs/plugin-patch.md` 或直接给上游提 PR。

---

## 常见问题

**Q：喊了没反应？**
看 `logs-live.txt`（程序会在同目录生成）。常见原因：
- 唤醒词没被识别：日志里会有 `heard='...'`，看你实际被听成了什么
- 麦克风底噪太高：日志里的 `noise floor` 会显示
- 快捷键没生效：确认键盘上真有右 Alt（紧凑键盘可能没有）

**Q：没有声音？**
- 程序启动时会打印 `输出设备：xxx`，确认是不是你想用的音箱
- 默认设备被切到显示器 HDMI 是常见坑，配置里 `audio.output_device` 可以指定设备编号

**Q：多个实例抢麦克风？**
程序自带端口锁（`127.0.0.1:8769`），重复启动的会自己退出，日志里能看到
`已有语音实例在跑（锁端口被占），这个退出`。

**Q：回答太慢？**
一轮 = 识别 0.5s + 模型 1.5~2s + 合成 2s。想更快就换小一点的模型，或把回答字数限短。

---

## 许可证

代码：**MIT**（见 `LICENSE`）。

**不含**任何声音、模型权重、桌宠素材。桌宠素材版权归各自作者，
`dsh-pet-live2d` 的素材是 CC BY-NC-SA（非商业），不要打包进任何仓库。
