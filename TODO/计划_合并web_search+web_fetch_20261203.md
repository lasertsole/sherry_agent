# 计划：合并 web_search + web_fetch → web

- 日期：2026-12-03
- 状态：**待评审**

---

## 1. 目标

2 工具 → 1 工具，与 `browser(action=...)` 同构的合并模式。

```
web(action="search", query="...")
web(action="fetch", url="...")
```

## 2. 工具设计

```python
class WebTool(BaseTool):
    name: str = "web"
    description: str = (
        "Web search and page fetch.\n"
        "Actions:\n"
        "- search: search the web for results (args: query)\n"
        "- fetch: fetch a URL and return its text content (args: url)\n"
        "Typical: search → pick relevant URL → fetch."
    )

class WebInput(BaseModel):
    action: str = Field(
        description="search | fetch",
        json_schema_extra={"enum": ["search", "fetch"]},
    )
    query: str | None = Field(default=None, description="Search query; search.")
    url: str | None = Field(default=None, description="URL to fetch; fetch.")
```

## 3. 改动

| 文件 | 改动 |
|---|---|
| `agent/tools/web/__init__.py` | 新建合并工具，按 action 分发到原 search/fetch handler |
| `agent/tools/web/web_search.py` | 保留 handler 逻辑，注册名从独立工具改为被合并工具调用 |
| `agent/tools/web/web_fetch.py` | 同上 |
| `agent/tools/__init__.py` | `build_web_search_tool` + `build_web_fetch_tool` → `build_web_tool` |

### 与 ToolResult 压缩计划的依赖

如果 ToolResult 计划（metadata 驱动）已先实施，`_TOOL_SUMMARY_TEMPLATES` / `microcompact_compactable_tools` / `READ_ONLY_TOOLS` 已删除，改为在工具 metadata 里声明。此时 web 合并工具只需在类定义里加：

```python
metadata: dict = {
    "compactable": True,
    "prune_summary": "web",
    "concurrent_safe": True,
}
```

如果 ToolResult 计划尚未实施，还需更新写死名单：
- `parallel_safety.py`：`READ_ONLY_TOOLS` 删除 `web_search`/`web_fetch`，加 `web`
- `pub/func/message/tool_output_prune.py`：`_TOOL_SUMMARY_TEMPLATES` 删除 `web_search`/`web_fetch`，加 `web`
- `config/features/agent_side/summarization.py`：`microcompact_compactable_tools` 同上

## 4. HITL

web_search 和 web_fetch 都是只读操作，不需要 HITL 审批。无影响。

## 5. 不做

- 不改搜索/抓取的底层逻辑（SearXNG / HTTP fetch 不变）
- 不合并到 browser（browser 控制嵌入式 Chromium 页面，web 是无头搜索/抓取，职责不同）

## 6. 实现顺序

1. 新建 `web` 合并工具
2. 保留原 search/fetch handler 作为内部调用
3. 更新 `__init__.py` 注册
4. 更新 parallel_safety / prune / microcompact 工具名
5. 删除旧工具注册 + 测试适配

## 7. 验收

- `web(action="search", query="python cdp")` 返回搜索结果
- `web(action="fetch", url="https://example.com")` 返回页面内容
- parallel_safety / prune / microcompact 用 `web` 而非 `web_search`/`web_fetch`
