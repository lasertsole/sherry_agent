# 计划：BrowserManager 底层切换到 DrissionPage + 工具表面对齐 agent-browser

- 日期：2026-12-03
- 状态：**待评审**
- 来源：Sherry 的 `browser(action=...)` 工具只有 9 个 verb，缺少 hover/select/check/drag/upload/wait/get 等。当前用裸 CDP（33 处 `transport.call()`、手写 JS 注入）实现每个 verb。对比 Playwright（需 Node.js 子进程，不可接受）、pyppeteer（维护停滞）、裸 CDP 手写（可行但工作量大），**DrissionPage** 是最佳选择：纯 Python、CDP 直连、能连已有 Chromium、缺失功能全有原生 API、活跃维护。

---

## 0. 为什么选 DrissionPage

### 对比矩阵

| 维度 | 裸 CDP（当前） | Playwright | pyppeteer | **DrissionPage** |
|---|---|---|---|---|
| 纯 Python | ✅ | ❌ Node.js driver ~50MB | ✅ | ✅ |
| 连已有 Chromium | ✅ | ✅ `connect_over_cdp` | ✅ `connect(browserURL)` | ✅ `set_address` + `existing_only` |
| hover | ❌ 需手写 | ✅ | ✅ | ✅ `element.hover()` |
| select | ❌ 需手写 | ✅ | ✅ | ✅ `element.select()` |
| check | ❌ 需手写 | ✅ | ❌ | ✅ `element.check()` |
| drag | ❌ 需手写 | ✅ `drag_to` | ❌ | ✅ `element.drag_to()` |
| upload | ❌ 需手写 | ✅ `set_input_files` | ✅ `uploadFile` | ✅ `element.input(files)` 自动检测 file input |
| wait | ❌ 需手写 | ✅ | ✅ `waitFor*` | ✅ `element.wait()` / `page.wait` |
| CDP 逃逸口 | ✅ 本身就是 | ✅ `new_cdp_session` | ❌ | ✅ `page.run_cdp()` |
| screencast | ✅ 裸 CDP | ✅ CDPSession | ❌ | ✅ `page.run_cdp("Page.startScreencast")` |
| 维护状态 | N/A | ★★★★★ Microsoft | ★★☆☆☆ 停滞 | ★★★★☆ 活跃 |
| 依赖大小 | 0 | ~40MB | ~2MB | ~5MB |
| 新进程 | 0 | +1 Node.js | 0 | 0 |

### DrissionPage 的关键优势

1. **纯 Python，零 Node.js**：依赖 `websocket-client`、`lxml`、`requests`、`psutil`，全纯 Python
2. **CDP 原生**：用 `websocket-client` 直连 Chromium CDP（和 Sherry 当前的 `websockets` 库同性质）
3. **`page.run_cdp()` 是原生 CDP 逃逸口**：screencast 直接用 `page.run_cdp("Page.startScreencast", ...)`，不需要 Playwright 的 `new_cdp_session` 那层封装
4. **`element.input(files)` 自动检测 file input**：内部自动调 `DOM.setFileInputFiles`，比 Playwright 的 `set_input_files` 还省一步
5. **能连已有 Chromium**：`ChromiumOptions().set_address("127.0.0.1:9222").existing_only()` 连接到 Sherry 已启动的 Chromium，不启动新实例
6. **活跃维护**：v4.1.1.4，中国开发者社区活跃

---

## 1. 架构

### 当前（裸 CDP）

```
browser_cdp.py                    browser_manager.py
┌──────────────────┐              ┌──────────────────────────┐
│ launch_browser() │ → Chromium   │ CdpConnection (WebSocket) │
│ CdpConnection    │              │   transport.call("Page.navigate")
│   .call("CDP…")  │              │   _eval_raw(_SNAPSHOT_JS)
│   .on("event")   │              │   transport.call("Input.dispatchMouseEvent")
└──────────────────┘              └──────────────────────────┘
```

### 目标（DrissionPage）

```
browser_cdp.py (保留 launcher)     browser_manager.py (重写)
┌──────────────────┐              ┌──────────────────────────┐
│ launch_browser() │ → Chromium   │ ChromiumPage             │
│ resolve_executable│              │   .get(url)              │
│                  │              │   .ele("css").click()    │
│ (launch only,    │              │   .ele("css").hover()    │
│  不再需要         │              │   .ele("css").select(v)  │
│  CdpConnection)  │              │   .ele("css").input(f)   │
│                  │              │   .get_screenshot()       │
│                  │              │   .run_cdp("Page.startScreencast")
└──────────────────┘              └──────────────────────────┘
```

- 保留 `launch_browser()`（Chromium 启动逻辑：anti-throttle flags、user_data_dir、DevToolsActivePort 读取）
- 删除 `CdpConnection` 类（DrissionPage 内部管理 WebSocket CDP 连接）
- BrowserManager 持有 `ChromiumPage` 对象，所有操作委托给 DrissionPage API
- Screencast 通过 `page.run_cdp()` 发原始 CDP 命令

### 连接方式

```python
from DrissionPage import ChromiumOptions, ChromiumPage

# 复用 Sherry 已启动的 Chromium
co = ChromiumOptions()
co.set_address(f"127.0.0.1:{self._launched.port}")
co.existing_only()  # 不启动新实例，连不上就报错
page = ChromiumPage(addr_or_opts=co)
```

---

## 2. 功能映射

### 现有 verb → DrissionPage API

| Verb | 当前（裸 CDP） | DrissionPage | 变化 |
|---|---|---|---|
| `navigate` | `Page.navigate` | `page.get(url)` | 简化 |
| `snapshot` | 187 行手写 `_SNAPSHOT_JS` | `page.eles()` + `page.run_js()` 或保留自定义 JS（见 §3） | 简化 |
| `click` | `Input.dispatchMouseEvent` + JS 解析 ref→坐标 | `element.click()` | 简化 |
| `type` | JS 聚焦 + `Input.insertText` | `element.input(text)` | 简化 |
| `press` | `Input.dispatchKeyEvent` + key table | `Actions.type(keys)` | 简化 |
| `scroll` | JS `window.scrollBy` | `page.scroll()` | 简化 |
| `screenshot` | `Page.captureScreenshot` | `page.get_screenshot()` | 简化 |
| `console` | CDP `Log.enable` + 事件 | `page.run_cdp("Log.enable")` + 事件监听 | 保持 |
| `network` | CDP `Network.enable` + 事件 | `page.run_cdp("Network.enable")` + 事件监听 | 保持 |
| `evaluate` | `Runtime.evaluate` | `page.run_js(expr)` | 简化 |

### 新增 verb（全部 DrissionPage 原生 API）

| Verb | DrissionPage API | 说明 |
|---|---|---|
| `hover` | `element.hover()` | 鼠标悬停 |
| `select` | `element.select(value)` | 下拉选择 |
| `check` | `element.check()` | 复选框勾选 |
| `drag` | `element.drag_to(target)` | 拖拽 |
| `upload` | `element.input(file_paths)` | 文件上传（自动检测 `<input type="file">`） |
| `wait` | `element.wait(timeout)` / `page.wait()` | 显式等待 |
| `get` | `element.text` / `element.attr(name)` / `element.rect` | 元素信息 |
| `check_state` | `element.states.is_displayed` / `.is_enabled` / `.is_checked` | 元素状态 |

### ref 体系

DrissionPage 用 CSS 选择器/XPath 定位元素，不自带 ref 体系（`e1`/`e2`）。Sherry 的 snapshot 需要继续生成 ref：

**方案**：保留 Sherry 的 `_SNAPSHOT_JS` 逻辑（提取元素 + 分配 ref + XPath），但改为通过 `page.run_js()` 执行而不是裸 CDP 的 `Runtime.evaluate`。ref → XPath → `page.ele('xpath://...')` 定位元素。

```python
# snapshot: 用 page.run_js 执行自定义 JS，提取元素 + ref + xpath
raw = page.run_js(_SNAPSHOT_JS.replace("__MAX_ELEMENTS__", str(limit)))
elements = json.loads(raw)["elements"]

# click by ref: ref → xpath → DrissionPage 元素
xpath = page_refs[ref]  # snapshot 时存的 xpath
element = page.ele(f"xpath:{xpath}")
element.click()
```

### 自动截图

```python
_PAGE_CHANGING_ACTIONS = frozenset({
    "navigate", "click", "type", "press", "scroll",
    "hover", "select", "check", "drag", "upload",
})

async def _attach_auto_screenshot(page: ChromiumPage, action: str, result, ...):
    if action not in _PAGE_CHANGING_ACTIONS:
        return result
    if not config.get("auto_screenshot", False):
        return result
    try:
        png = page.get_screenshot(as_bytes="png")
        limit = int(config.get("auto_screenshot_max_bytes", 512_000))
        if len(png) <= limit:
            image_block = {
                "type": "image_url",
                "image_url": {"url": f"data:image/png;base64,{base64.b64encode(png).decode()}"},
            }
            if isinstance(result, list):
                return result + [image_block]
            return [image_block]
    except Exception:
        pass
    return result
```

---

## 3. Snapshot 策略

DrissionPage 没有类似 Playwright `aria_snapshot()` 的内置无障碍树 API。两个选择：

### 方案 A：保留自定义 JS（推荐）

继续用 Sherry 的 `_SNAPSHOT_JS`，但通过 `page.run_js()` 执行。JS 逻辑不变（提取可交互元素 + ref + xpath），只是执行通道从裸 CDP `Runtime.evaluate` 换成 DrissionPage `page.run_js()`。

**优点**：snapshot 输出格式不变，模型侧行为不变，零回归风险。

### 方案 B：用 DrissionPage 的 `page.eles()` + `page.run_js()`

```python
elements = page.eles("css:a,button,input,select,textarea,[role]")
for i, el in enumerate(elements):
    ref = f"e{i+1}"
    info = {
        "ref": ref,
        "tag": el.tag,
        "type": el.attr("type"),
        "name": el.text[:140],
        "href": el.attr("href"),
    }
```

**缺点**：`page.eles()` 返回 DrissionPage 元素对象，每个元素都要多次属性调用，性能不如一次 JS 注入提取全部信息。

**推荐方案 A**：保留 `_SNAPSHOT_JS`，用 `page.run_js()` 执行。ref → xpath → `page.ele(f"xpath:{xpath}")` 定位。

---

## 4. Screencast

DrissionPage 的 `page.run_cdp()` 是原生 CDP 逃逸口，直接发 CDP 命令：

```python
# 启动 screencast（与当前裸 CDP 完全相同的命令）
page.run_cdp("Page.startScreencast", {
    "format": "jpeg",
    "quality": config["screencast_quality"],
    "maxWidth": config["screencast_max_width"],
    "maxHeight": config["screencast_max_height"],
})

# 监听 screencast 帧
# DrissionPage 的 CDP 事件监听
page.driver.on("Page.screencastFrame", lambda params: _on_frame(page, params))
```

`browser_ws.py` 的 WebSocket 推帧逻辑不变，只是帧来源从 `CdpConnection.on()` 换成 DrissionPage 的 CDP 事件回调。

---

## 5. 改动细节

### 5.1 依赖

`pyproject.toml`：

```toml
dependencies = [
    # ...
    "DrissionPage>=4.1,<5",
]
```

依赖链：`websocket-client`、`lxml`、`requests`、`cssselect`、`click`、`tldextract`、`psutil`、`DrissionGet`、`DrissionRecord` — 全纯 Python，无 Node.js。

### 5.2 BrowserManager 重写

**文件**：`server/service/browser_manager.py`

```python
from DrissionPage import ChromiumOptions, ChromiumPage

class BrowserManager(...):
    _page: ChromiumPage | None = None

    async def ensure_started(self) -> None:
        # 1. 启动 Chromium（复用现有 launch_browser）
        self._launched = launch_browser(self._config)
        # 2. 用 DrissionPage 连接
        co = ChromiumOptions()
        co.set_address(f"127.0.0.1:{self._launched.port}")
        co.existing_only()
        self._page = ChromiumPage(addr_or_opts=co)

    async def navigate(self, session_id, url, page_id=None):
        self._page.get(url)
        return {"page": ..., "url": self._page.url, "title": self._page.title}

    async def click(self, session_id, ref=None, x=None, y=None, ...):
        if ref:
            xpath = self._refs[ref]
            element = self._page.ele(f"xpath:{xpath}")
            element.click()
        else:
            self._page.actions.move_to(x, y).click()
        return {"clicked": True}

    async def hover(self, session_id, ref=None, x=None, y=None, ...):
        if ref:
            xpath = self._refs[ref]
            element = self._page.ele(f"xpath:{xpath}")
            element.hover()
        else:
            self._page.actions.move_to(x, y)
        return {"hovered": True}

    async def select_option(self, session_id, ref, value, ...):
        xpath = self._refs[ref]
        element = self._page.ele(f"xpath:{xpath}")
        element.select(value)
        return {"selected": value}

    async def drag(self, session_id, ref, target_ref, ...):
        src = self._page.ele(f"xpath:{self._refs[ref]}")
        tgt = self._page.ele(f"xpath:{self._refs[target_ref]}")
        src.drag_to(tgt)
        return {"dragged": True}

    async def upload_file(self, session_id, ref, files, ...):
        xpath = self._refs[ref]
        element = self._page.ele(f"xpath:{xpath}")
        element.input(files)  # 自动检测 <input type="file"> → DOM.setFileInputFiles
        return {"uploaded": True}

    async def screenshot(self, session_id, full_page=False, ...):
        png = self._page.get_screenshot(as_bytes="png", full_page=full_page)
        # 保存到 scratch dir 并返回路径
        ...
```

### 5.3 删除的代码

| 删除 | 文件 | 行数 | 理由 |
|---|---|---|---|
| `CdpConnection` 类 | `browser_cdp.py` | ~100 行 | DrissionPage 内部管理 WebSocket CDP |
| `_KEY_TABLE` | `browser_manager.py` | ~20 行 | `Actions.type(keys)` 替代 |
| 33 处 `transport.call()` | `browser_manager.py` | ~33 处 | DrissionPage API 替代 |
| `_eval_raw` | `browser_manager.py` | ~15 行 | `page.run_js()` 替代 |

**净减**：~170 行手写 CDP 代码。`_SNAPSHOT_JS` 保留（改用 `page.run_js()` 执行）。

### 5.4 保留的代码

| 保留 | 理由 |
|---|---|
| `launch_browser()` / `resolve_executable()` | Chromium 启动逻辑（flags、profile、port 探测） |
| `_SNAPSHOT_JS` | 自定义元素提取 JS（改用 `page.run_js()` 执行） |
| `BrowserPage` dataclass | 页面元数据 |
| 页面池/LRU/空闲清理 | 会话级页面管理 |
| `browser_ws.py` | screencast WebSocket 推帧 |
| `browser(action=...)` merged tool schema | 上层工具表面 |

### 5.5 新增 verb handler

**文件**：`agent/tools/browser/tools/` 下新增 8 个 handler（与现有 `browser_click.py` 同构）

| 文件 | Verb | 核心调用 |
|---|---|---|
| `browser_hover.py` | hover | `manager.hover(session_id, ref, x, y)` |
| `browser_select.py` | select | `manager.select_option(session_id, ref, value)` |
| `browser_check.py` | check | `manager.set_checked(session_id, ref, checked)` |
| `browser_drag.py` | drag | `manager.drag(session_id, ref, target_ref)` |
| `browser_upload.py` | upload | `manager.upload_file(session_id, ref, files)` |
| `browser_wait.py` | wait | `manager.wait_for(session_id, target, ...)` |
| `browser_get.py` | get | `manager.get_element_info(session_id, ref, target)` |
| `browser_check_state.py` | check_state | `manager.check_state(session_id, ref, target)` |

### 5.6 更新 merged tool

**文件**：`agent/tools/browser/tools/browser_merged.py`

```python
BROWSER_ACTIONS: tuple[str, ...] = (
    "navigate", "snapshot", "click", "type", "press", "scroll",
    "screenshot", "console", "network",
    # 新增
    "hover", "select", "check", "drag", "upload", "wait", "get", "check_state",
)
```

### 5.7 配置新增

**文件**：`config/features/infra_side/browser_agent.py`

```python
# 新增字段
auto_screenshot: int              # 1=操作后自动截图（默认 0）
auto_screenshot_max_bytes: int    # 截图大小上限（默认 512KB）
wait_default_timeout_s: float     # wait 默认超时（默认 5.0s）
```

---

## 6. 实现顺序

| 阶段 | 内容 | 风险 | 工作量 |
|---|---|---|---|
| **Phase 1** | 添加 DrissionPage 依赖 + `set_address` 连接 | 低 | 小 |
| **Phase 2** | 重写现有 9 个 verb 为 DrissionPage API | 中 | 中 |
| **Phase 3** | Screencast 迁移到 `page.run_cdp()` | 中 | 中 |
| **Phase 4** | 新增 8 个 verb | 低 | 中 |
| **Phase 5** | 自动截图 | 低 | 小 |
| **Phase 6** | 更新 SKILL.md + 删除死代码 | 低 | 小 |

Phase 2 是关键风险点——现有 9 个 verb 的行为必须保持一致。

---

## 7. 验收

### Phase 1-2 验收（现有功能回归）

| 操作 | 命令 | 结果 |
|---|---|---|
| navigate | `browser(action="navigate", url="https://example.com")` | 页面打开 |
| snapshot | `browser(action="snapshot")` | 返回元素树 + ref |
| click | `browser(action="click", ref="e1")` | 元素被点击 |
| type | `browser(action="type", ref="e2", text="hello")` | 文本输入 |
| screenshot | `browser(action="screenshot")` | 返回 PNG |
| screencast | 浏览器面板显示实时画面 | WebSocket 推帧正常 |

### Phase 4 验收（新功能）

| 操作 | 命令 | 结果 |
|---|---|---|
| hover | `browser(action="hover", ref="e3")` | 元素被悬停 |
| select | `browser(action="select", ref="e5", value="opt1")` | 下拉选中 |
| check | `browser(action="check", ref="e2")` | 复选框勾选 |
| drag | `browser(action="drag", ref="e1", target_ref="e4")` | 拖拽完成 |
| upload | `browser(action="upload", ref="e1", files=["test.pdf"])` | 文件上传 |
| wait | `browser(action="wait", wait_target="text", wait_text="Done")` | 等到文本出现 |
| get | `browser(action="get", get_target="text", ref="e3")` | 返回元素文本 |
| check_state | `browser(action="check_state", state_target="visible", ref="e3")` | true/false |

### Phase 5 验收（自动截图）

| 条件 | 结果 |
|---|---|
| `auto_screenshot=1` + click | tool result 包含文本 + PNG |
| `auto_screenshot=0`（默认） | 行为不变 |

---

## 8. 不做的事

| 项 | 理由 |
|---|---|
| 删除 `launch_browser()` | Chromium 启动逻辑保留 |
| 用 DrissionPage 自带的 Chromium | Sherry 有定制 flags 和 user_data_dir |
| 删除 `_SNAPSHOT_JS` | 保留（改用 `page.run_js()` 执行），ref 体系不变 |
| 删除 `browser_evaluate` 独立工具 | 保留（安全逃逸口） |
| 引入 Node.js | DrissionPage 纯 Python，不需要 |
| 跨浏览器（Firefox/Safari） | Sherry 只用 Chromium，不需要 |
