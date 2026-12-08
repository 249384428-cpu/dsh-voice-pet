# 让 dsh-pet-live2d 支持"外部说话 / 演戏 / 语音状态"

本项目的"大脑"和语音引擎需要桌宠插件多几个 HTTP 接口。上游（MIT）还没有这些，
这里是补丁说明。**改的是第三方插件，升级会被覆盖，升级后需要重新打一遍。**

目标文件：`<DSH_HOME>/profiles/desktop/node_modules/dsh-pet-live2d/lib/`
（先备份 `index.js` 和 `client.js`）

## 1. 宿主半区 `index.js`

### 1.1 ActivityHub 加两个方法

```js
// 让宠物用原生对话框说一句话
say(text) {
  const line = typeof text === "string" ? text.trim() : ""
  if (line === "") return
  const payload = { type: "say", text: line.slice(0, 200), at: Date.now() }
  for (const listener of this.listeners) {
    try { listener(payload) } catch { /* 断掉的流 */ }
  }
}

// 让它演一套：台词 + 表情 + 动作
act(payload) {
  const d = payload !== null && typeof payload === "object" ? payload : {}
  const frame = {
    type: "act",
    text: typeof d.text === "string" ? d.text.slice(0, 200) : "",
    emotion: typeof d.emotion === "string" ? d.emotion : "",
    motion: typeof d.motion === "string" ? d.motion : "",
    at: Date.now(),
  }
  for (const listener of this.listeners) {
    try { listener(frame) } catch { /* 断掉的流 */ }
  }
}

// 语音状态：listening / talking / idle
voiceState(state) {
  const payload = { type: "voice", state: typeof state === "string" ? state : "idle", at: Date.now() }
  for (const listener of this.listeners) {
    try { listener(payload) } catch { /* 断掉的流 */ }
  }
}
```

### 1.2 加三个路由

```js
function sayRoute(hub) {
  return {
    kind: 'exact',
    path: API + '/say',
    handler: async (req, res) => {
      if (!loopbackOnly(req)) { res.writeHead(403); res.end(); return }
      if (req.method !== 'POST' || hub === undefined) { res.writeHead(405); res.end(); return }
      let body = ''
      try {
        for await (const chunk of req) body += chunk
        const parsed = JSON.parse(body === '' ? '{}' : body)
        const text = typeof parsed.text === 'string' ? parsed.text.trim() : ''
        if (text === '') { sendJson(res, 400, { ok: false }); return }
        hub.say(text)
        sendJson(res, 200, { ok: true })
      } catch { sendJson(res, 400, { ok: false }) }
    },
  }
}

function actRoute(hub) {
  return {
    kind: 'exact',
    path: API + '/act',
    handler: async (req, res) => {
      if (!loopbackOnly(req)) { res.writeHead(403); res.end(); return }
      if (req.method !== 'POST' || hub === undefined) { res.writeHead(405); res.end(); return }
      let body = ''
      try {
        for await (const chunk of req) body += chunk
        hub.act(JSON.parse(body === '' ? '{}' : body))
        sendJson(res, 200, { ok: true })
      } catch { sendJson(res, 400, { ok: false }) }
    },
  }
}

function voiceStateRoute(hub) {
  return {
    kind: 'exact',
    path: API + '/state',
    handler: async (req, res) => {
      if (!loopbackOnly(req)) { res.writeHead(403); res.end(); return }
      if (req.method !== 'POST' || hub === undefined) { res.writeHead(405); res.end(); return }
      let body = ''
      try {
        for await (const chunk of req) body += chunk
        const parsed = JSON.parse(body === '' ? '{}' : body)
        hub.voiceState(typeof parsed.state === 'string' ? parsed.state : 'idle')
        sendJson(res, 200, { ok: true })
      } catch { sendJson(res, 400, { ok: false }) }
    },
  }
}
```

### 1.3 注册到路由表

```js
const routes = [catalogRoute(), assetRoute(), runtimeRoute(), eventsRoute(hub),
                sayRoute(hub), voiceStateRoute(hub), actRoute(hub)]
```

## 2. 浏览器半区 `client.js`

### 2.1 顶部加一个状态对象

```js
const VOICE_STATE = { value: "idle" };
```

### 2.2 SSE 消息处理里加三个分支

在 `onMessage` 里、解析完 `payload` 之后：

```js
// 大脑让它演：台词 + 表情 + 动作
if (payload?.type === "act") {
  const EMOTION_TO_EXPR = {
    happy: "开心兴奋", excited: "开心兴奋", shy: "脸红", love: "爱心眼",
    sad: "悲伤", cry: "大哭", angry: "生气", confused: "问号", dizzy: "晕晕",
  };
  if (typeof payload.text === "string" && payload.text !== "") showBubble(payload.text, true);
  if (typeof payload.emotion === "string" && payload.emotion !== "") {
    try { flashExpression(EMOTION_TO_EXPR[payload.emotion] || payload.emotion); } catch {}
  }
  if (typeof payload.motion === "string" && payload.motion !== "") {
    try { motion.current.playOnce(payload.motion, 0, { kind: "phase", force: true }); } catch {}
  }
  return;
}

// 外部说话（语音助手）
if (payload?.type === "say" && typeof payload.text === "string" && payload.text !== "") {
  showBubble(payload.text, true);
  return;
}

// 语音状态：对话中点击不再抢气泡
if (payload?.type === "voice") {
  VOICE_STATE.value = typeof payload.state === "string" ? payload.state : "idle";
  return;
}
```

### 2.3 showBubble 支持强制显示

```js
const showBubble = useCallback((text, force) => {
  if (!FLAGS.bubbleEnabled && force !== true) return;
  if (typeof text !== "string" || text === "") return;
  setBubble(text);
  window.clearTimeout(bubbleTimer.current);
  bubbleTimer.current = window.setTimeout(() => setBubble(null), TUNING.bubbleHoldMs);
}, []);
```

### 2.4 点击互动交给大脑

`onUp` 里 `else if (state.onModel)` 分支改成：

```js
} else if (state.onModel) {
  lastInteraction.current = Date.now();
  const brainKind = (state.onTail && FLAGS.tailEnabled) ? "tail"
    : ((state.onHead && FLAGS.patEnabled) ? "head" : "click");
  // 动作照常播（文字交给大脑）
  if (state.onTail && FLAGS.tailEnabled) {
    const list = interactionReactions("tailReactions");
    if (list.length > 0) runReactionRef.current(pick(list));
  } else if (state.onHead && FLAGS.patEnabled) {
    const list = interactionReactions("patReactions");
    if (list.length > 0) runReactionRef.current(pick(list));
  }
  askBrain(brainKind, () => {
    if (brainKind === "tail") sayBubble(pick(bubblesNow().tail));
    else if (brainKind === "head") sayBubble(pick(bubblesNow().pat));
    else sayBubble(pick(bubblesNow().click));
  });
  return;
```

其中 `askBrain`：

```js
const askBrain = useCallback((kind, fallback) => {
  try {
    fetch("http://127.0.0.1:8768/react", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ kind }),
      mode: "cors",
      keepalive: true,
    }).then((r) => { if (!r.ok) throw new Error("brain " + r.status); })
      .catch(() => { try { fallback(); } catch {} });
    return true;
  } catch { try { fallback(); } catch {} return false; }
}, []);
```

### 2.5 相位台词交给大脑（可选）

相位气泡那行：

```js
if (phaseBubble !== undefined && phaseBubble.text !== "") {
  let answered = false;
  try {
    fetch("http://127.0.0.1:8768/phase", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ phase }),
      mode: "cors",
      keepalive: true,
    }).then((r) => { if (!r.ok) throw new Error(); answered = true; })
      .catch(() => { if (!answered) showBubble(phaseBubble.text); });
  } catch { showBubble(phaseBubble.text); }
}
```

## 3. 生效方式

- 宿主（`index.js`）改动要**重启 DSH**
- 浏览器半区（`client.js`）改动要**页面刷新**（重启 DSH 最稳）
- 插件升级会覆盖这两个文件，升级后重新打
