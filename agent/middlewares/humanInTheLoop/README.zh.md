# Human-In-The-Loop (HITL) 中间件

[**English**](README.md) · [**中文**](README.zh.md) · [**한국어**](README.ko.md) · [**日本語**](README.ja.md)

hermes-agent 管道的完整人机回环中间件。提供多层审批门控，涵盖命令执行（硬线/危险检测）、文件写入、MCP 工具调用、破坏性斜杠命令和平台用户许可——全部通过单一中间件钩子管理。

---

## 目录

- [架构概览](#架构概览)
- [层级参考](#层级参考)
  - [1. 硬线与危险检测](#1-硬线与危险检测)
  - [2. 写入审批门](#2-写入审批门)
  - [3. 中断管理器](#3-中断管理器)
  - [4. MCP 交互许可](#4-mcp-交互许可)
  - [5. 看板故障分类](#5-看板故障分类)
  - [6. 智能审批](#6-智能审批)
  - [7. 配对存储](#7-配对存储)
  - [8. 斜杠确认](#8-斜杠确认)
- [中间件钩子](#中间件钩子)
- [配置](#配置)
- [审批钩子系统](#审批钩子系统)
- [工具审批持久化](#工具审批持久化)
- [文件结构](#文件结构)

---

## 架构概览

HITL 中间件由七个独立的子门控组成，由 `HumanInTheLoop` 中间件类统一编排：

```
HumanInTheLoop
├── ApprovalPipeline      (approval.py — 分层命令审批)
│   ├── detect_hardline_command()
│   ├── detect_dangerous_command()
│   └── smart_approve()
├── WriteApprovalGate     (gates.py — 文件/内存写入门控)
├── InterruptManager      (gates.py — 按会话中断标志)
├── MCPElicitationConsent (gates.py — MCP 服务器许可)
├── KanbanTriage          (gates.py — 任务故障分类)
├── PairingStore          (gates.py — 平台用户许可)
└── SlashConfirm          (gates.py — 破坏性斜杠确认)
```

每个门控均可独立实例化和测试。`HumanInTheLoop` 中间件将它们串联起来，并通过标准的 `AgentMiddleware` 生命周期钩子（`after_model`、`wrap_tool_call`、`awrap_tool_call`、`abefore_agent`）对外暴露。

---

## 层级参考

### 1. 硬线与危险检测

**文件：** `detection.py`

两个静态模式匹配器，无副作用对命令进行分类：

| 函数 | 用途 |
|---|---|
| `detect_hardline_command(cmd)` | 对照 `HARDLINE_PATTERNS` 检查——**直接拒绝**的命令（不弹卡、不能批准、任何访问模式都绕不过）：`rm -rf` 作用于绝对路径或带 `--no-preserve-root`、`mkfs`、`dd if=… of=/dev/…`、`shutdown` / `reboot`、fork 炸弹、`chmod -R 777 /`、`> /dev/sdX`、`sysctl -w`、`iptables -F` |
| `detect_dangerous_command(cmd)` | 对照 `DANGEROUS_PATTERNS` 检查——具有高破坏潜力的命令（`DROP TABLE`、`shutdown`、`rm`、强制推送等） |

两者都返回第一个匹配的模式（字符串）或 `None`。

### 2. 写入审批门

**文件：** `gates.py` — 类 `WriteApprovalGate`

管理对文件或内存目标的待定写入操作。每次写入通过唯一 ID 追踪，等待审批或拒绝：

| 方法 | 描述 |
|---|---|
| `request_write(target, content, session_id)` | 提交写入请求等待审批。返回包含追踪 `write_id` 的 `ApprovalResult`。 |
| `approve_write(session_id, write_id)` | 批准待定的写入。 |
| `reject_write(session_id, write_id)` | 拒绝待定的写入。 |
| `get_pending_writes(session_id, target)` | 列出待定写入，可选按目标类型过滤。 |

### 3. 中断管理器

**文件：** `gates.py` — 类 `InterruptManager`

按会话的布尔标志，用于在执行过程中拦截工具调用：

| 方法 | 描述 |
|---|---|
| `set_interrupt(session_id, active=True)` | 设置或清除中断标志。 |
| `is_interrupted(session_id)` | 检查会话是否被中断。 |
| `clear_interrupt(session_id)` | 清除中断标志（便捷别名）。 |

当中断被设置时，`wrap_tool_call` / `awrap_tool_call` 钩子会返回状态为 `"error"` 的 `ToolMessage`，阻止执行。

### 4. MCP 交互许可

**文件：** `gates.py` — 类 `MCPElicitationConsent`

针对可能产生副作用的 MCP（模型上下文协议）服务器：

| 方法 | 描述 |
|---|---|
| `request_consent(server_name, session_id)` | 向用户发起中断，请求对 MCP 服务器交互的明确许可。 |

### 5. 看板故障分类

**文件：** `gates.py` — 类 `KanbanTriage`

追踪任务故障，用于看板式分类升级：

| 方法 | 描述 |
|---|---|
| `report_task_failure(task_id, session_id)` | 注册任务故障。返回 `TriageStatus`（故障次数达到配置的 `kanban_recurrence_limit` 时为 `TRIAGE`，否则为 `BLOCKED`）；不抛出异常。 |
| `resolve_triage(task_id, session_id)` | 将已分类的任务标记为已解决。 |

### 6. 智能审批

**文件：** `approval.py` — 类 `ApprovalPipeline`

可配置的多层审批管道：

| 层级 | 机制 |
|---|---|
| **层 1 — 硬线检测** | 始终拦截的命令（`rm -rf`、`format` 等） |
| **层 2 — 危险检测** | 标记的命令（`DROP TABLE`、`shutdown` 等） |
| **层 3 — 终端模式** | 委托审批策略处理终端命令 |
| **层 4 — 工具审批** | 插件升级的工具审批（`request_tool_approval`） |
| **层 5 — 会话缓存** | 已批准的工具按会话缓存，避免重复提示 |
| **层 6 — 智能审批** | `smart_approve()` — 基于命令内容和上下文的启发式自动批准/自动拒绝 |
| **层 7 — 人工中断** | 回退到 `interrupt()` 等待用户决策 |

管道对外暴露供外部调用：

| 方法 | 描述 |
|---|---|
| `check_command(command, session_id)` | 运行硬线 + 危险检测。返回 `ApprovalResult`。 |
| `check_command_with_approval(command, session_id, prompt_fn)` | 完整管道，包含智能审批和人工中断。 |
| `smart_approve(command)` | 仅运行启发式审批（不含检测或中断）。 |
| `request_tool_approval(name, args, session_id)` | 插件升级的工具审批检查。 |
| `approve_tool_for_session(name, args, session_id)` | 将会话期间已批准的工具缓存。 |

### 7. 配对存储

**文件：** `gates.py` — 类 `PairingStore`

平台级别的用户白名单管理：

| 方法 | 描述 |
|---|---|
| `is_user_allowed(platform, user_id)` | 检查用户是否在指定平台上获得批准。 |
| `approve_user(platform, user_id)` | 将用户添加到白名单。 |
| `revoke_user(platform, user_id)` | 从白名单中移除用户。 |

### 8. 斜杠确认

**文件：** `gates.py` — 类 `SlashConfirm`

针对破坏性斜杠命令（如 `/reset`、`/kill`）的确认门控：

| 方法 | 描述 |
|---|---|
| `confirm_destructive(action, session_id)` | 发起中断，请求用户确认破坏性操作。返回 `ApprovalResult`。 |

---

## 中间件钩子

`HumanInTheLoop` 类通过四个钩子接入代理生命周期：

| 钩子 | 用途 |
|---|---|
| `after_model` / `aafter_model` | 拦截 LLM 输出。对每次工具调用：运行命令审批、写入门控检查、`interrupt_on` 配置检查和插件升级审批。被拦截的工具调用替换为人工的 `ToolMessage` 结果；若本次全部调用都被拦截，返回值还会设置 `jump_to: "model"`（`@hook_config(can_jump_to=["model"])`），让模型获得恢复调用而非图直接结束。 |
| `wrap_tool_call` | 在执行任何工具前检查中断标志。如果会话被中断，返回一个错误的 `ToolMessage`。 |
| `awrap_tool_call` | `wrap_tool_call` 的异步变体。 |
| `abefore_agent` / `before_agent` | 重置每轮状态（清除 `turn_interrupted` 标志）。 |

### 中断流程

```
LLM 输出 → after_model
  ├── 硬线/危险检查（层 1-2）
  ├── 写入审批门控（仅内存写入）
  ├── interrupt_on 配置检查
  ├── 插件工具审批（层 4）
  └── 修正后的 tool_calls + 人工 ToolMessage

每个工具调用 → wrap/awrap_tool_call
  └── 中断标志检查 → 拦截或放行
```

### 外部路径中断（`external_file_access`）

并非所有中断都来自本中间件。当文件工具（`read_file`、`write_file`、`patch_file`、`search_files` 等）通过 `agent/tools/pub_base/path_utils.py::resolve_external_path()` 解析路径时，只有位于 `ROOT_DIR` 之外、且未命中 YOLO 排除列表（安全地板）的路径才会走到**第六层**门禁：一个**不**由 `interrupted_tools` 驱动、由工具层直接发起的 `interrupt()`，它有自己的决策集：

- `approve` —— 仅允许该文件（本会话有效，子代理继承）；
- `approve_dir` —— 允许该文件所在的整个目录（本会话内前缀匹配，子代理同样继承）；
- `yolo` —— 永久允许所有外部路径（写入全局 YOLO 标志）；
- `reject` —— 拒绝本次访问。

访问模式开关**不能**解除这道闸门：只有在这张卡上选 `yolo`（持久全局标记 `external_path_yolo`）或把目录加入允许列表才行。处于 `full_access` 的会话访问根目录之外的路径时，仍然会看到这张卡。

▶️ 详见：[wiki/sandbox/isolation/README.zh.md](../../../wiki/sandbox/isolation/README.zh.md#5-外部文件路径门禁文件工具)。

---

## 配置

所有配置通过 `HITLConfig` 数据类（定义在 `types.py`）传递：

| 字段 | 类型 | 默认值 | 描述 |
|---|---|---|---|
| `mode` | `ApprovalMode` | `SMART` | `SMART`、`MANUAL` 或 `OFF` |
| `interrupted_tools` | `dict[str, bool \| dict]` | `{}` | 通过 `interrupt_on` 配置门控的工具名称。每个条目可以是布尔值（默认允许决策 `["approve", "edit", "reject"]`）或包含 `allowed_decisions` 和可选的 `description` 可调用对象的字典。 |
| `interrupt_on` | 已弃用 | — | 已被 `interrupted_tools` 替代。 |
| `write_approval_memory` | `bool` | `False` | 通过 `WriteApprovalGate` 门控内存写入。 |
| `description_prefix` | `str` | `"Action requires human approval"` | 人类可读操作描述的前缀。 |
| `kanban_recurrence_limit` | `int` | `3` | 升级到 `TriageStatus.TRIAGE` 之前的故障次数。 |

### 示例

```python
from agent.middlewares.humanInTheLoop import HumanInTheLoop, HITLConfig, ApprovalMode

middleware = HumanInTheLoop(
    HITLConfig(
        mode=ApprovalMode.SMART,
        interrupted_tools={
            "terminal": {"allowed_decisions": ["approve", "reject"]},
            "memory": True,
        },
        write_approval_memory=True,
        kanban_recurrence_limit=3,
    )
)
```

---

## 会话访问模式

会话级的三种力度，决定这个会话能无人值守地做多少事。它们由聊天工具栏的访问模式控件
（`GET/PUT /sessions/access_mode`）掌控，存在内存态会话状态寄存器里
（`runtime/session/state_keys.py`），因此切换从下一次工具调用起生效。

| 模式 | 标志 | 行为 |
|---|---|---|
| `confirm_all` | `hitl:session_confirm_all` | 严格：每条终端命令、每次文件改动（`write_file` / `patch_file`）都要确认。普通命令也问，智能审批被跳过，且本会话已记住的首次确认被忽略——同一个工具每次调用都会再问。硬拉黑名单与用户 deny 规则仍然直接拦截。 |
| `auto_edit` | — | 默认：只有危险或不确定的调用才弹卡。文件改动**从不**询问——编辑由读前写许可证、外部路径卡与 `PathGuard` 约束，而不是靠一次弹卡；`first_call_confirmation_enabled` 可以另行恢复「首次问一次」的提醒。 |
| `full_access` | `hitl:session_yolo` | 全量旁路（YOLO）：该会话不再弹审批卡。硬拉黑名单、deny 规则与外部路径拒绝清单依然生效。 |

`auto_edit` 与 `full_access` 真正的区别（已对照实现逐条验证）：

* **危险命令**（命中 `detect_dangerous_command`，例如相对路径的 `rm -rf dir`）——`auto_edit` 弹卡，`full_access` 直接执行；
* `sandbox=False`（有意绕过沙箱）——`auto_edit` 下 `terminal` 与 `python_repl` 都弹卡，`full_access` 跳过；
* clawhub 远程 npm 命令——`auto_edit` 必弹卡，`full_access` 跳过；
* 文件编辑——完全相同：两者都不问；
* 外部路径闸门、硬黑名单与用户 deny 规则——两者相同：硬黑名单永不放行，外部路径闸门只认它自己的持久标记（`external_path_yolo`），与访问模式无关。

严格标志与旁路标志互斥——`set_session_yolo()` 与 `set_session_confirm_all()`
互相清除，`auto_edit` 两个都清。审批卡上点 `yolo` 设置的正是控件读取的那个标志，
所以该会话随后会报告（并且可以从）`full_access` 切回。

## 审批钩子系统

注册外部回调，每次审批决策后触发：

```python
def log_approval(session_id: str, result: ApprovalResult):
    print(f"[{session_id}] {result.decision}: {result.reason}")


middleware.register_approval_hook(log_approval)
```

钩子接收会话 ID 和完整的 `ApprovalResult`。所有钩子都包裹在 try/except 中——失败的钩子不会阻塞审批流程。

---

## 工具审批持久化

工具调用的审批决策会持久化到 JSON 文件，进程重启后不丢失——内存寄存器中的决策则会随重启丢失。该存储按操作员隔离，并通过乐观的字节修订 CAS 更新。

- **存储与位置** — `ToolApprovalStore`（`approval_store.py`）维护 `SRC_DIR/data/approvals.json`（Sherry 自有运行时数据，与 boulder 指针、证据账本同一目录树；`SHERRY_APPROVAL_STORE_PATH` 可覆盖）。文件不存在表示"无已记录决策"；JSON 损坏时按空策略读取，并在下一次成功写入时替换。写入是原子的（临时文件 + `os.replace`），文件创建权限为 `0600`。只存工具名、参数哈希、判定（`allow`/`deny`）、原因与时间戳——绝不存原始工具参数或密钥。
- **字节修订 CAS** — 每次读取都会计算原始字节的 sha256 修订；仅当磁盘上的修订仍然匹配时写入才会落盘。竞争失败的写者会重新读取并重试有限次（`max_cas_retries`，默认 3），否则报告失败。进程内按路径串行化，跨进程写者通过 CAS 收敛。
- **操作员范围** — 决策以 `(操作员, 会话, 工具, 参数哈希)` 为键。`operator_scope()` / `set_operator()` 通过 `ContextVar` 设置当前操作员；未接入认证传输身份时，会话身份就是操作员范围的等价物。A 的审批对 B 不可见。
- **无操作员自动拒绝** — 当范围内没有操作员（或该轮次是无人系统注入：最后一条 human 消息带 `metadata.internal` / `metadata.origin == "cron"`）时，`ToolApprovalStore.evaluate()` 返回明确的自动拒绝；原本会 `interrupt()` 的门控——配置的 `interrupted_tools`、危险终端命令、沙箱绕过——改为返回错误 `ToolMessage`，不再为无法响应的人类挂起图。
- **HITL 集成** — `ApprovalPipeline.request_tool_approval` / `approve_tool_for_session` / `deny_tool_for_session` 读写该存储（旧的内存 `hitl:tool_approved:*` 缓存仍被读取并同步更新，存量会话不受影响）。批准或拒绝配置的 `interrupted_tools` 调用会记录决策，因此同一会话中的相同调用在重启后无需重新批准；`edit` 与 `yolo` 决策仍分别保持一次性 / 会话标志范围。

---

## 文件结构

```
agent/middlewares/humanInTheLoop/
├── __init__.py        # 公开导出
├── types.py           # 枚举、数据类、配置、存根
├── approval_scope.py  # 操作员 ContextVar + 无人轮次判定
├── approval_store.py  # 持久化审批存储（JSON + 字节修订 CAS）
├── detection.py       # 硬线 + 危险模式检测
├── approval.py        # 分层审批管道
├── gates.py           # 子门控（写入、中断、MCP、看板、配对、斜杠）
├── core.py            # HumanInTheLoop 中间件类
├── README.md          # 英文文档
└── README.zh.md       # 本文件（中文）
```
