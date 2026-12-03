# 计划：python_repl 支持图片返回

- 日期：2026-12-03
- 状态：**待评审**
- 来源：ZCode 的 `nodeRepl.emitImage()` 能向模型返回图片（截图、图表等）。Sherry 已有 `native_image_content()` 实现等效能力（browser_screenshot 在用），但 `python_repl` 只返回 stdout 文本，不支持图片。数据可视化（matplotlib 图表）、截图等场景需要 agent 多调一个 browser_screenshot 才能看到图。

---

## 1. 现有机制

```
python_repl 当前返回链：
  子进程执行 Python → stdout 输出 JSON {"out": "...", "err": "...", "exc": null}
  → 工具取 result["out"] → 返回纯文本 ToolMessage

browser_screenshot 的图片返回链（已有）：
  截图 → 保存 PNG 到磁盘 → native_image_content(session_id, text, png_path)
  → 返回 [text, {"type": "image_url", "image_url": {"url": "data:image/png;base64,..."}}]
  → 模型支持 vision 时直接看图，不支持时只看 text
```

`native_image_content` 已处理：vision 能力检测（auto/true/false 三态）、图片压缩（过大时缩放）、不支持 vision 时降级为纯文本。

## 2. 改动

### 2.1 子进程模板加 emit_image 函数

**文件**：`agent/tools/python_repl.py`（内嵌的 script 字符串模板）

```python
# 在子进程全局作用域加入
__images__ = []

def emit_image(path):
    """向模型发送图片（matplotlib 图表、截图等）。"""
    __images__.append(str(path))
```

### 2.2 JSON 信封加 images 字段

```python
# 成功路径
print(json.dumps({"out": out, "err": err, "exc": None, "tb": None, "images": __images__}), file=_real_stdout)

# 异常路径
print(json.dumps({"out": out, "err": err, "exc": repr(e), "tb": tb, "images": __images__}), file=_real_stdout)
```

### 2.3 工具返回处理调 native_image_content

```python
# python_repl.py 的结果格式化
result = json.loads(stdout)
images = result.get("images") or []

if result.get("exc"):
    # 错误路径不变
    return f"Error: {result['exc']}\n...", ran_sandboxed

text = result.get("out") or "(no output)"
if images:
    from agent.middlewares.media_pipeline.tool_media import native_image_content
    blocks = [text]
    for path in images:
        block = native_image_content(session_id, "", path)
        if isinstance(block, list):
            blocks.extend(block)
    return blocks if len(blocks) > 1 else text, ran_sandboxed
return text, ran_sandboxed
```

## 3. agent 使用方式

```python
# 数据可视化
import matplotlib.pyplot as plt
plt.plot([1,2,3], [4,5,6])
plt.title("Sales Trend")
plt.savefig("/tmp/chart.png")
emit_image("/tmp/chart.png")  # ← 模型直接看到图表

# 截图（配合 desktop CUA 计划）
from mss import mss
with mss() as sct:
    sct.shot(output="/tmp/screen.png")
emit_image("/tmp/screen.png")  # ← 模型直接看到截图
```

## 4. 不做

| 项 | 理由 |
|---|---|
| 新建 emitImage 全局对象 | Python 的 `emit_image()` 函数比 ZCode 的 `nodeRepl.emitImage` 更简单 |
| 自动检测图片文件 | 显式 `emit_image(path)` 比扫描 /tmp 更可控 |
| 多模态内容格式化 | 复用现有 `native_image_content`，已处理压缩/降级/能力检测 |
| 改 ToolMessage 类型签名 | 返回 `str | list[dict]` 与 browser_screenshot 一致，框架已支持 |

## 5. 验收

| 条件 | 结果 |
|---|---|
| `emit_image("/tmp/chart.png")` + 多模态模型 | tool result 包含文本 + image_url block，模型看到图表 |
| `emit_image("/tmp/chart.png")` + 非多模态模型 | tool result 只有文本（image block 被 scrub） |
| 不调 `emit_image` | 行为不变（只返回 stdout 文本） |
| `emit_image` 路径不存在 | 静默跳过（native_image_content fail-open） |
| 图片过大 | 自动压缩（native_image_content 已处理） |
