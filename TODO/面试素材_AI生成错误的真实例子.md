# 面试素材 — AI 生成错误代码/方案跑偏的真实例子

> 场景:面试官问"请举一个你在 agent 开发中遇到 AI 生成错误代码或方案跑偏的真实例子:你是怎么发现的,又是怎么纠正的"
> 来源:sherry_agent 代码质量审计 + 设计模式审计(2026-12-22,真实发生)

---

## 回答正文

我在给 sherry_agent 这个项目做全面代码质量审计时遇到过一个很典型的例子。

### 背景

sherry 是一个 ~14 万行的 AI agent 平台,Python 后端 + Vue 前端。我用多个 AI 子 agent 并行做静态扫描,生成了两份审计报告——一份代码质量、一份设计模式——总共 81 个发现。

### AI 生成了什么错误

第一轮报告里有 17 个发现是伪问题,分四种类型:

**第一种:事实性错误——AI 说某个东西不存在,其实存在**

一个发现说 `MemoryRepo[T]` 泛型基类只有一个 in-memory 实现,是"超前抽象"。我做了核验,grep 了 `superagent/app/store.py`,发现 SQLite Store 实现已经存在,泛型挣得其存在。AI 没查到是因为它只扫了 `core/` 目录没扫 `app/` 目录。

**第二种:误读代码语义**

一个发现说 `StreamDriver` 基类"无抽象方法,是代码共享非可替换"。我去读了 `driver.py:104,116`,发现基类有 `raise NotImplementedError` 的抽象方法和一个完整的 Template Method `drive()`,是教科书级的模板方法模式。AI 只看了类定义没看方法体。

**第三种:教条主义判断**

一个发现说 85 个 feature `TypedDict` 是"过度工程",应该用 `frozen dataclass`。核验后发现 TypedDict 给了真实的静态键名拼写检测和 per-field docstring,而且零运行时开销。AI 是在套教科书标准而不是看实际收益。

**第四种:把正确的代码当错误报**

一个发现说 `patch_apply.py` 的 `except (ValueError, TypeError): pass` 是"静默吞错误"。我读了上下文,发现它在 `_error_text()` 函数里——先尝试 JSON 解析错误文本,解析失败就 fall through 到 `return error` 返回原始字符串。调用方收到的是完整错误文本,没有丢失任何信息。AI 只看了 except 行没看函数返回路径。

### 我是怎么发现的

我加了一个验证环节——对每个发现派独立的核验 agent,要求它读实际代码、grep 全树、确认 file:line 证据。核验 agent 的指令明确要求"判断 REAL 还是 FALSE,给证据"。这一轮跑完,17 个伪问题暴露出来。

### 我是怎么纠正的

不是简单删掉就完。我在报告里加了"修订记录"段,每个剔除的发现标注删除理由和核验证据。降级的(比如从 HIGH 降到 LOW)也标注原因。同时核验还发现了 6 个之前漏掉的真问题——比如 ToolGuardrails 的 precheck 路径修改共享状态时不持锁(`tool_guardrails/core.py:1174-1281,1290,1316`),这是一个真实的线程竞态 bug,第一轮只把它当"设计气味"报了,核验时才发现是并发正确性 bug。

### 我学到了什么

AI 做 code review 的优势是覆盖面广——14 万行代码人工审完要几周,AI 几小时就扫完。但它会犯人类不会犯的错误:说某个文件不存在(其实是没扫到那个目录)、说某个方法没有抽象方法(其实是没读方法体)。这些错误的特点是**听起来很合理**——每个伪问题都有"技术理由"支撑,不读代码就会被说服。

所以我现在做 AI 审计时固定加一个验证层:每个发现必须经过独立核验(读代码 + grep 全树 + 证据链),不经过核验的发现不进报告。这个验证层本身也用 AI 做,但指令不同——核验 agent 的目标是"推翻发现",不是"确认发现",这样避免确认偏差。

---

## 证据清单(面试官追问时用)

### 17 个伪问题明细

| # | 发现 | 类型 | 为什么是伪问题 | 核验证据 |
| --- | --- | --- | --- | --- |
| B11 | patch_apply except pass 静默吞错 | 误读语义 | 是 `_error_text()` 内 JSON 解析 fallback,fall through 到 `return error` | `patch_apply.py:169-179` |
| B16 | _BUSY_TIMEOUT_MS 30000 vs 10000 冲突 | 事实错误 | 不同 store 不同用途(coordination 顾问 30s vs high_risk_guard 热路径 10s) | `coordination.py:44`/`high_risk_guard_store.py:64` |
| B18 | CELL_PORT=8080 硬编 | 教条主义 | 标准容器实践(固定内端口+动态宿主端口映射) | `container.py:196` `-p host:CELL_PORT` |
| F9 | 8 个空 catch 无日志掩盖损坏 | 误读语义 | 全部有注释且是 fail-safe(缓存读失败/私有模式/离线),有 fallback | `subagent-sync.ts:107`/`db.ts:557` |
| F10 | 30 处 String(e) 丢栈 | 教条主义 | 面向用户显示 e.message 是正确做法;String(e) 是非 Error throw 的防御 fallback | 前端错误显示不需栈 |
| F11 | 装饰性图片 alt="" | 误读语义 | 4 处逐个确认均为装饰性,空 alt 是 WCAG 推荐做法 | ArtifactImageGallery/BrowserHistoryDropdown/BrowserPanel |
| F13 | 全仓 1 处 !important | 教条主义 | 1 处可忽略 | `main.css:294` |
| F14 | 空 style 块 | 误读语义 | 只有注释无规则,无法泄漏 | `AvatarCropDialog.vue:206` |
| D7/D12 | runtime/hooks Service Locator 泄漏 | 教条主义 | 是破 agent↔server 真实多层环的干净 leaf-module 方案;替代方案更差 | `runtime/hooks.py:1-9` |
| D8/D13 | PromptDataProvider 胖 Protocol 违反 ISP | 教条主义 | 12 方法从消费者(prompt assembler)视角内聚;唯一实现是薄转发器 | `runtime/data_provider.py:49-126` |
| D15 | 85 TypedDict 过度工程 | 教条主义 | 给静态键名校验+per-field docstring,零运行时开销 | `config/features/agent_side/*.py` |
| D16 | wasm_plugin 超前抽象 | 事实错误 | 活跃子系统(`build_wasm_tools` 在 `_MAIN_TOOLS_BUILDERS`),6 模块是关注分离非后端抽象 | `agent/tools/wasm_plugin/host.py` |
| D18 | MemoryRepo 超前抽象 | 事实错误 | 已有第二实现 `superagent/app/store.py`(SQLite Store) | `superagent/app/store.py:1` |
| D31 | 跳父 __init__ 脆弱 | 误读语义 | 有文档的刻意适配(避免父的 loop 绑定) | `thread_safe_checkpointer.py:209-211` |
| D32 | StreamDriver 无抽象方法 | 事实错误 | 有 `NotImplementedError` 抽象方法+Template Method `drive()` | `driver.py:104,116,136` |

### 6 个漏发现的真问题

| # | 问题 | 第一轮怎么漏的 | 核验怎么发现的 |
| --- | --- | --- | --- |
| B29 | ToolGuardrails precheck 无锁竞态 | 当"设计气味"报了(D5),没识别为并发 bug | 核验 agent 读 precheck 路径发现 `_state_lock` 只在 POST-check 持有,PRE-check 无锁修改共享状态 |
| B30 | thinking_control 模块级 dict 不修剪 | 记录了 ~80 个 dict 但没检查哪些缺修剪 | 核验 agent grep `pop`/`clear`/`prune` 发现 thinking_control 和 todo_continuation 全树无清理路径 |
| B31 | todo_continuation _reminded_plans 不修剪 | 同 B30 | 同 B30 |
| B32 | 78 处 `raise Y(...)` 丢 `from exc` | 审计了错误处理但没查异常链保留 | 核验 agent grep `except.*as exc.*raise` 发现 78 处无 `from exc` |
| B33 | code_intel indexer N+1 INSERT | 没覆盖查询效率维度 | 核验 agent 读 indexer 循环内 `conn.execute("INSERT")` 逐条非 executemany |
| F23 | BrowserPanel 可聚焦 img 无障碍名 | 审计了 a11y 但把所有空 alt 都当装饰性 | 核验 agent 发现该 img 有 `tabindex=0`+`@keydown`(可聚焦+交互)但 `alt=""`(无障碍名空),违反 WCAG 4.1.2 |

### B29 竞态 bug 详解(面试官追问"那个 bug 怎么修"时用)

**问题**:`agent/middlewares/tool_guardrails/core.py` 的 `_state_lock`(`:622`)只在 POST-check `_wrap_tool_call_impl`(`:886`)持有;PRE-check `_wrap_tool_call_precheck`(`:1174-1281`)在 `wrap_tool_call`(`:1290`)/`awrap_tool_call`(`:1316`)直接调用**无锁**修改 `gs.turn_tool_calls`/`gs.signature_intercepts`/`gs.blocked_signatures`/`gs.halt_decision`/`gs.blocked_tool_repeats`。sync 路径在线程池跑并行工具调用 → 真实线程竞态,可丢/双计条目 → 错误 BLOCK/HALT。

**修法**:precheck 也持 `with self._state_lock(session_id)`,然后在此基础上叠 denial 熔断器(挂在 ReviewDecision.Denied 计数上)。

---

## 追问预案

### "你怎么知道核验 agent 本身没犯错?"

两层防护:
1. 核验 agent 必须给 file:line + 代码片段(可人工抽查)
2. 核验结果与原始发现的分歧本身就是信号——分歧大的我会人工看一眼

如果核验 agent 也错了(极少),会在后续实现阶段暴露(代码改不出来或测试跑不过)。

### "这和传统 code review 有什么不同?"

传统 review 是人审人,慢但准;AI 审 AI 是快但有一个系统性偏差(确认偏差——发现 agent 倾向于"找到问题"而非"确认没问题")。加验证层是把"快但偏"变成"快且校准过"。关键是验证 agent 的指令要和发现 agent 的指令**反向**——一个找问题,一个推翻问题。

### "为什么不直接用人工审?"

14 万行代码,人工审完要几周。AI 2 小时扫完+1 小时核验,产出 64 个真问题(81-17+6)。人工连 64 个都未必能全覆盖。但人工不会犯"说文件不存在其实存在"这种错。所以最优解是 AI 做广度覆盖 + 人工做分歧裁决。

### "这个验证层模式能用到 agent 本身吗?"

能。sherry 的 Guardian(G1 计划)就是同样的思路——主 LLM 做 action,第二模型做审查。两个模型的指令是反向的:主模型目标是"完成任务",Guardian 目标是"拦截不安全 action"。这和审计里的"发现 agent vs 核验 agent"是同构的。

### "你在其他 agent 开发中也遇到过类似的事吗?"

遇到过。agent 生成代码时常见的错误模式:
1. **幻觉 API**:调用不存在的库函数(类似"说文件不存在其实存在")
2. **上下文截断**:只读了文件前半部分就下结论(类似"说方法没抽象其实没读方法体")
3. **教条套用**:不管上下文硬套设计模式(类似"TypedDict 过度工程")

通用解法是一样的:验证层 + 反向指令 + 证据链要求。

---

## 一句话总结(电梯演讲版)

> 我用 AI 给 14 万行代码做审计,第一轮报了 81 个问题,核验后发现 17 个是伪问题(AI 说文件不存在其实存在、说方法没抽象其实没读方法体)、还漏了 6 个真问题(包括一个线程竞态 bug 被当设计气味报了)。修法是加一个验证层:核验 agent 指令是"推翻发现"而非"确认发现",每个发现必须给 file:line 证据链才进报告。核心教训是 AI 的错误听起来很合理——不读代码就会被说服。
