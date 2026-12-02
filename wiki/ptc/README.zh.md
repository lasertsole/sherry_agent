# 🧰 程序化工具调用（PTC）

[**English**](README.md) · **中文** · [한국어](README.ko.md) · [日本語](README.ja.md)

> 本文是[子代理设计页](../subagent/README.zh.md)（让 `execute_code` 仅归 executor 的两轴角色模型）、[子代理系统 README](../../agent/tools/subagent/README.zh.md)（角色表中列出该工具的运行时与 API 参考）与[工具沙箱页](../sandbox/README.zh.md)（`terminal`、`python_repl` 与 PTC 的 `execute_code` 所解析的隔离栈）的设计层姊妹篇。本页记录 PTC 是什么、脚本为何在独立进程中执行、它如何抵达真实工具、这层约束真正保证了什么，以及在哪些地方它诚实地弱于 OS 沙箱。

事实来源：`agent/tools/ptc/**`、`agent/middlewares/summarization/ptc_todo_synthesis.py`、`config/features/agent_side/ptc.py`、`config/features/agent_side/tools_timeouts.py`、`agent/tools/subagent/types/functional_role.py`、`agent/tools/subagent/spawn/core.py`、`agent/tools/subagent/spawn/system_prompt.py`、`agent/tools/pub_base/env_scrub.py`、`agent/tools/pub_base/sandbox.py`、`tests/agent/tools/ptc/**` 与 `tests/agent/middlewares/test_ptc_todo_synthesis.py`。下文每一条陈述均已对照该源码核实。

## 目录

- [总览](#-总览)
- [设计理由](#-设计理由)
- [协议与产物](#-协议与产物)
- [重放与预跑](#-重放与预跑)
- [安全模型](#-安全模型)
- [配置](#-配置)
- [限制](#-限制)
- [失败模式](#-失败模式)
- [测试地图](#-测试地图)
- [相关文档](#-相关文档)

## 🎯 总览

程序化工具调用（PTC）是 `execute_code` 工具背后的能力：模型编写一段 Python 脚本，脚本通过生成的包装器同步调用 Sherry 的真实工具。它针对的是逐轮工具循环处理不佳的形态——三次以上且之间夹有处理逻辑的工具调用、循环与分支形态的工具使用，以及在进入模型上下文之前就应被过滤的大体积工具输出。

| 问题 | 答案 |
|------|------|
| 谁可以调用？ | 仅 `executor` 功能角色；闸门是 `PTC_ROLES`，因此主代理与其他任何功能角色都看不到该工具 |
| 脚本在哪里执行？ | 在独立的 Python 子进程中，每次调用现场派生并拥有自己的进程组，超时即整组终止 |
| 脚本如何抵达工具？ | `from sherry_tools import ...`——生成的 stub，每个包装器都是一条经 loopback TCP 发往父进程 RPC 服务的换行分隔 JSON 请求 |
| 工具运行在谁的会话中？ | 子进程自己的 `child_session_key`，在工具构造时绑定并注入每一次 RPC 派发——永远不是脚本参数 |
| 返回什么？ | 一个 JSON 信封，含 `status`（`ok` / `timeout` / `error` / `budget_exceeded` / `sandbox_unavailable`）、`output`、`error`、`exit_code` 与 `tool_calls_made` |

脚本就是普通 Python 加上生成的包装器——没有 async、没有上下文对象，每个工具一次同步调用：

```python
from sherry_tools import json_parse, read_file

raw = read_file("README.md")
print(json_parse(raw)["total_lines"])
```

```text
executor child agent
  └─ execute_code(code)
       └─ run_ptc: RPC listener + temp dir + sherry_tools.py stub + wrapper script
            └─ python child process  (restricted builtins, scrubbed env, own process group)
                 └─ from sherry_tools import read_file
                      └─ one-shot TCP to 127.0.0.1:<ephemeral port>
                           └─ parent event loop → real BaseTool.ainvoke(session_id=<child key>)
```

## 🧠 设计理由

**独立进程，而非进程内 `exec`。** “受限 builtins”与“清洗过的环境”只有在解释器是一次性的时候才有意义。父进程在子进程中装入精简的 `__builtins__` 命名空间，并把 `env=scrub_env()` 交给一个它可以 SIGKILL 的进程。墙钟预算需要可被杀死的进程组；意外的死循环、崩溃或 fork 炸弹都留在子进程内。进程内 `exec` 会与父进程共享全局变量，无法以上述方式终止。

**做桥接，而非传递工具对象。** 真实工具是异步 `BaseTool`：需要父进程事件循环、模型提供方配置，以及用于解析状态的会话——这些恰恰不该进入一次性解释器。生成的 stub 只通过 socket 传参数，父进程用 `asyncio.run_coroutine_threadsafe` 把每个请求派发到自己的事件循环上，因此阻塞的子进程永远不会阻塞父进程的异步工作。

**与 `python_repl` 的分工。** 两个执行面都以镜像的受限 builtins 集合与同一个 `scrub_env` 执行模型编写的 Python，也都从会话的项目目录解析子进程启动目录（只有未绑定项目时才回退 `ROOT_DIR`）。它们的形态不同：`python_repl` 在 30 秒预算内运行单个代码片段且没有任何工具访问；`execute_code` 则运行更长的脚本（120 秒预算），可以同步调用最多 50 次真实工具。正是这份额外的触达使 PTC 仅限 executor，也正是它额外引入进程组、RPC 桥、调用预算与导入白名单的原因。executor 角色保留 `python_repl`；PTC 是增量能力，不是替代品。两者也解析同一套 OS 原生沙箱后端：PTC 子进程的 argv 会被完全按 `sandbox=True` 的 `python_repl` 调用那样包装（见[工具沙箱页](../sandbox/README.zh.md)），`auto` 降级与 `required` 拒绝的语义见[限制](#-限制)。

**工具面只有一处命名闸门。** `PTC_ROLES`——`agent/tools/subagent/types/functional_role.py` 中包含 `executor` 的唯一集合——同时被注入点（`spawn/core.py`，位于角色 allow/deny 策略之后）与提示词构建器（`spawn/system_prompt.py`，一个 PTC 指引小节）读取。因此工具面与它的提示词小节不可能各自漂移，executor 的角色定义文件也不必携带任何 PTC 专属接线。

**故障关闭的工具集合。** `build_ptc_tool` 用白名单过滤子进程可用的工具，并剔除 `execute_code` 自身。列出 executor 并未携带的工具是无害的；实际执行的是交集，而 `sessions_spawn` / `sessions_yield` / `sessions_kill` / `sessions_steer` / `memory` / `skill_manage` / `question` 永远不在候选之中。

## 🔌 协议与产物

八个模块，各担一责：

| 产物 | 职责 |
|------|------|
| `tool.py` | 定义 `ExecuteCodeTool`（`execute_code`），绑定子会话，将 `available_tools` 与 `ptc_allowed_tools` 求交，并依据实时工具 schema 渲染面向模型的描述 |
| `runner.py` | `run_ptc` 编排单次调用：启动 RPC 服务、创建临时目录、生成 `sherry_tools.py`、写入包装脚本、生成一次性 RPC token、用 OS 原生沙箱后端包装子进程 argv、派生子进程、捕获并截断输出，最后清理 |
| `rpc_server.py` | loopback TCP 监听器：按行解析 JSON 请求、用每次运行的 token 校验每一帧、执行每脚本调用预算，并把每次调用派发到父事件循环 |
| `stub_generator.py` | 从每个工具的 `tool_call_schema` 推导 `ToolStub` 规格，并渲染 `sherry_tools.py` 模块——每个工具一个同步包装器，外加本地辅助函数；RPC 调用从 `SHERRY_PTC_RPC_TOKEN` 读取 token，而不是把 token 嵌入其中 |
| `builtins.py` | 持有子进程的精简 builtin 命名空间与导入白名单，并把两者渲染进包装脚本 |
| `scripts.py` | 在 skill 顶层 `scripts/` 下解析 `ptc__<plan_key>__<step_id>.py`；歧义、越界、超大都 fail-open |
| `compiler.py` | 把一个 step 的已验证证据变成重放源码；只做静态导入/语法校验，绝不执行脚本 |
| `ptc_todo_synthesis.py` | standalone todolist 没有子代理 handoff 时，从主 agent trajectory 合成 `success_steps`；diff `todowrite` 结果并按 todo 窗口分段工具 |

线协议是双向的、每行一个 JSON 对象：

```json
{"tool": "read_file", "args": {"file_path": "README.md"}, "token": "<一次性 token>"}
{"ok": true, "result": "..."}
{"ok": false, "error": "PTC call budget exhausted", "code": "PTCCallBudgetExceeded"}
```

**签名保真。** stub 参数取自 `tool_call_schema` 而非 `args_schema`，因此框架注入的参数（例如 `session_id`）永远不会成为可调用参数。必填字段渲染为必填参数；可选字段以 Python 字面量形式渲染其默认值，而无法用字面量表达的默认值回退为 `None`——无论如何，真实工具会对每次调用重新校验。生成的模块还携带三个绝不触碰 RPC 桥的本地辅助函数：`json_parse`（宽松的 `json.loads`）、`shell_quote`（`shlex.quote`）与 `retry`（指数退避）。

**产物与生命周期。** 每次调用都会获得全新的 `sherry_ptc_*` 临时目录，内含 `sherry_tools.py` 与包装脚本；子进程唯一的路径增补是 `PYTHONPATH=<tmpdir>`。子进程环境还携带本次运行的一次性 RPC token（`SHERRY_PTC_RPC_TOKEN`），生成的 stub 读取它并在每次请求中发送；token 由 `secrets.token_urlsafe` 生成，仅内存存活，绝不写入 `sherry_tools.py` 或任何其它文件。当后端可用时，子进程 argv 还会经 `backend.wrap(argv, env, writable_roots, allow_network=True)` 包装（即[工具沙箱](../sandbox/README.zh.md)中的沙箱路径）；进程仍以 `start_new_session=True` 派生，超时即对整组发 SIGKILL。包装器把用户脚本的 stdout 与 stderr 捕获进缓冲区，向真实 stdout 打印单个 JSON 信封，runner 据此归类出 `status` 字段。`finally` 块停止 RPC 服务、join 其线程、删除临时目录，并在子进程意外存活时再次击杀。

**子会话。** `spawn/core.py` 把本次运行的 `child_session_key` 作为工具的会话传入，`rpc_server.py` 则通过 runnable config 把它注入每次 `ainvoke` 调用。脚本无法提供或伪造会话：`session_id` 根本不是工具参数。

## 🔁 重放与预跑

`run_ptc` 还有第二种**系统触发**的用法：重放已验证的 TaskFlow step。它**不是** `execute_code`——LLM 不选择脚本、不在重放时写脚本，也不执行该 step。

```text
plan 完成
  └─ skill review 通过
       └─（ptc_prefill_enabled）为每个成功 step 编译一个脚本：
            skills/auto/<owning-skill>/scripts/ptc__<plan_key>__<step_id>.py

TaskFlow step spawn
  └─ _execute_subagent_scoped
       └─ 仅 executor：解析 plan_key + step_id，找到唯一脚本
            ├─ run_ptc(role-filtered tools_map, child session, cwd=spawned cwd)
            │    ├─ ok + exit 0 + stdout 非空 + calls_log 全 ok + schema 通过
            │    │    → 跳过 _build_child_agent / LLM / goal loop；stdout 即结果
            │    └─ 否则 → 渲染 [PTC Pre-run Progress] → 正常 React
            └─ 无脚本 / 歧义 / 非法 id / 非 executor → 正常 React
```

**触发点。** 重放由正常的 TaskFlow step spawn 触发，不是工具调用，也不是 skill review 自己执行。prefill 钩子在 `_execute_subagent_scoped` 的 `_build_child_agent` 之前；总开关是 `PTC["ptc_prefill_enabled"]`（默认 `False`）。仅 `functional_role in PTC_ROLES`（executor）生效。`plan_key` 从**根主会话**的 `run.controller_session_key` 归一化后取得，因为嵌套 spawn 的直接 requester 可能是子会话 key。

**成功条件。** `status == "ok"`、`exit_code == 0`、`output` 非空、`calls_log` 非空且每条 `ok is True`；spawn 带 `output_schema` 时还要通过 `validate_structured_output`。成功后不 build child agent、不建 checkpointer、不跑 completion judge 和 goal loop；脚本 stdout 作为 `result_text`，run 以 `handoff=None` 完成。

**失败条件。** 任一不满足都把 `[PTC Pre-run Progress]` 追加到 child 初始消息，再走正常 React。块里列出已完成前缀（副作用真实存在，不要重做）和第一个失败调用。`calls_log` 同时记录工具抛异常和返回 `ToolMessage(status="error")` 的调用；每条是有界、JSON-safe 的预览，不是完整结果。脚本 catch 住工具错误也计为失败。

**脚本归属与查找。** 编译器只返回源码；调用方静态校验后通过 `skill_manage(action="write_file")` 写入变更 skill 的顶层 `scripts/`。查找是 `AUTO_SKILLS_DIR/**/scripts/` 下精确 basename 的文件扫描：0 个、多个、路径越界、symlink、非法 `step_id`、超大文件全部回退 React，绝不猜。`compiler.py` 负责 prompt/静态校验，`scripts.py` 负责查找/读取。

**已知限制。** 仅 executor，保持 PTC 角色边界。MVP 不做跨 step 重试的 journal：重新 spawn 可能重复脚本副作用。plan/代码变化后脚本可能过期；观察开关就是为了先量化这一点。PTC 处理工具调用级预跑；LDW 负责 step 级 journal 重放。

### standalone todolist 合成

当计划只用了 `todowrite`、没有子代理 handoff 时，`_compile_ptc_scripts` 会回退到 `ptc_todo_synthesis.synthesize_todo_success_steps(session_id)`。它读取主 agent trajectory，比较相邻的 `todowrite` 结果（回读的 todo 列表带稳定 `todo_id`，且能忽略尾随的 fan-out 提醒），再把每个 todo 从 `in_progress` 到 `done` / `completed` 之间的非 `todowrite` 工具归入该 todo 的窗口。每个工具生成一条 `success_step`：`step_id=todo-<id>`、`step` 为 todo 内容、`flow_id=""`，随后进入未改动的 `compile_step_script`。

这里只编译、不立即预跑：standalone todolist 不 spawn 子代理，因此当下不会触发 PTC prefill。脚本写入 PTC 命名空间（`ptc__<plan_key>__todo-<id>.py`），若该步骤之后变成 TaskFlow step 且 `step_id` 匹配，就会被命中。带 `flow_id` 的 todo 会被忽略。解析全程 fail-open——trajectory 读不到或 payload 非标准时，就不写脚本。

## 🔒 安全模型

以下控制属于能力削减，而非 OS 边界——诚实定位见[限制](#-限制)。

1. **环境清洗。** 子进程环境从 `scrub_env()` 出发：名称含 `KEY`、`TOKEN`、`SECRET`、`PASSWORD`、`CREDENTIAL`、`PASSWD`、`AUTH`、`DSN`、`WEBHOOK`、`BEARER` 或 `APIKEY`（大小写不敏感）的变量被丢弃，Sherry 自身的 `*_API_KEY` 变量被显式拒绝，而 `PATH` 等关键名称依照精确名称优先级保留。随后 runner 只增补 `PYTHONPATH`、`PYTHONUNBUFFERED` 与本次运行的一次性 RPC token（`SHERRY_PTC_RPC_TOKEN`）。
2. **受限 builtins。** 包装器以精简的 `__builtins__` 执行用户代码：`open`、`exec`、`eval`、`compile`、`globals`、`locals`、`input`、`breakpoint` 均不存在，`exit`、`quit`、`help` 同样缺席。`print`、集合类型与 `getattr` 系列内省辅助函数则保留。
3. **受控导入。** `__import__` 没有被整体移除——导入字节码需要它——但被替换为只解析白名单的守卫（`sherry_tools`、`json`、`re`、`math`、`time`、`csv`、`datetime`、`collections`、`itertools`、`functools`、`statistics`、`string`、`textwrap`、`decimal`、`random`、`fractions`、`heapq`、`bisect`）。`import os` 抛 `ImportError`；`json` 与 `sherry_tools` 放行。
4. **每脚本工具调用预算。** RPC 服务拒绝第 51 次调用：预算检查在派发之前运行，超限抛 `PTCCallBudgetExceeded`，信封状态变为 `budget_exceeded`。未知工具名被拒绝且不消耗预算。
5. **墙钟超时与进程组击杀。** 子进程在 `ptc_timeout_seconds`（120 秒）下运行。超时后 runner 对整组进程发 SIGKILL（`start_new_session=True`），孙进程随之死亡；随后捕获管道中尚存的所有输出并报告 `status: "timeout"`。
6. **输出截断上限。** stdout 截断于 50 KB、stderr 截断于 10 KB，各自带有显式的 `...[truncated N bytes]` 标记，之后信封才抵达模型。
7. **RPC 仅绑 loopback 且要求一次性 token。** 监听器在 `127.0.0.1` 上绑定临时端口；构造函数直接拒绝 `0.0.0.0`、`::` 与空主机，且在把地址交给子进程之前会再次核验。每一帧请求还必须携带子进程从 `SHERRY_PTC_RPC_TOKEN` 读取的一次性 token；服务端以常量时间比较，缺失或错误的 token 会让它立即关闭连接、不回任何响应，因此游离的本机进程既无法调用工具，也无法探知猜测是否接近。
8. **子会话隔离。** 每一次派发的工具调用都在其 runnable config 中携带子进程的 `session_id`，工具据此针对子会话解析状态。父会话永远不会经 PTC 暴露。
9. **防递归与特权剔除。** `execute_code` 不在自身白名单中，spawn、memory、技能管理与提问类工具被配置排除——脚本无法在沙箱内派生代理、管理技能或询问用户。
10. **主代理不可见。** `_MAIN_TOOLS_BUILDERS` 中没有注册任何 PTC 构建器；该工具只在子代理解析组装时构造，且仅当角色属于 `PTC_ROLES`。
11. **每次内部调用都过高危闸。** RPC 分发应用与 `ToolGuardrails` 相同的判定表（`pub_base/high_risk_gate.py`）：已执行操作账本、关键字注册表与已记录的审批。被拒的调用会作为失败步骤写进脚本的 `calls_log`，于是预跑退回 ReAct，由正常审批流程接手——脚本永远不能自我批准，拒绝也不会被静默吞掉。普通工具（读/写/改/搜/网页）在元数据处短路，根本不打开账本。编译阶段会跳过证据命中拦截词的步骤，因此"只可能在重放时失败"的脚本根本不会被写出；逃生开关 `HIGH_RISK_GUARD["replay_path_gate_enabled"]` 可恢复加闸前的行为。

## ⚙️ 配置

| 键 | 默认值 | 管辖范围 |
|----|--------|----------|
| `ptc_timeout_seconds` | 120 | 单个脚本的墙钟预算，以及单次工具调用的派发窗口 |
| `ptc_max_tool_calls` | 50 | 单个脚本在触发预算错误前可派发的工具调用数 |
| `ptc_max_stdout_bytes` | 50000 | 截断之前保留的子进程 stdout 字节数 |
| `ptc_max_stderr_bytes` | 10000 | 截断之前保留的子进程 stderr 字节数 |
| `ptc_allowed_tools` | `read_file`、`write_file`、`patch_file`、`terminal`、`search_files`、`web_search` | 与子进程可用工具求交的白名单 |
| `ptc_prefill_enabled` | `False` | 启用 skill review 脚本编译与 spawn 侧 PTC 预跑；观察期保持关闭 |
| `extraction.flow_extraction_enabled`（预设角色 → 高级） | `True` | 面向用户的流程复用开关；全局控制编译半边（PTC + LDW），会话侧只读。重放已存在的脚本不受此开关限制 |
| `ptc_script_max_bytes` | `20480` | 从 skill `scripts/` 读取的脚本大小上限 |
| `ptc_compile_max_attempts` | `2` | JSON/语法失败时的编译尝试次数；编译绝不执行脚本 |

该对象位于 `config/features/agent_side/ptc.py`；`config/features/agent_side/tools_timeouts.py` 中的共享逐工具注册表也声明了 `ptc_timeout_seconds` 并取相同的 120 秒默认值，而 runner 的超时来自 `PTC` 对象。PTC 没有新增任何 pip 依赖：其实现是标准库加上项目既有的 LangChain 与 loguru。

## ⚠️ 限制

- **它本身并不是 OS 级沙箱。** 受限命名空间与导入守卫约束的是字面脚本能指称的名字，但 `getattr` 及其他内省 builtins 仍然可用，因此有决心的脚本可以沿可达对象继续走，触及其字面表面之外的更多能力。这属于受限命名空间层级——与既有 `python_repl` 包装器 builtins 同级。在此之上，只要存在可用的后端，子进程 argv 现在就会被 `terminal` 与 `python_repl` 所解析的同一套 OS 原生沙箱后端（Linux 的 bubblewrap、macOS 的 Seatbelt）包装，从而获得它们的写包含与敏感路径读屏蔽。仍有两个诚实的提醒：`SANDBOX_POLICY=auto`（默认）且无可用后端时，运行会在恰好一条 loguru 警告后降级为无沙箱；PTC 传入 `allow_network=True`，bwrap 因此在 `--unshare-all` 旁加上 `--share-net`——子进程必须能连到父进程的 loopback RPC 监听，私有网络命名空间会让工具桥不可达。写/读沙箱不变。后端本身见[工具沙箱](../sandbox/README.zh.md)。
- **超时取消是尽力而为。** 当工具调用超出派发窗口，服务会取消自己持有的 future，但已开始在父循环上执行的协程仍可能跑完；脚本收到超时错误，而工具的副作用可能仍在继续。
- **每次调用都付启动成本。** 没有预热池：每次 `execute_code` 都创建临时目录、生成 stub、启动 RPC 线程与全新解释器，再全部拆除。一次再简单的调用也要付出一次进程启动。
- **子进程的工作目录是会话的项目目录。** `ExecuteCodeTool._resolve_cwd()` 使用会话绑定，spawn 侧重放会转发 `run.spawned_cwd`；`ROOT_DIR` 只在没有绑定项目时兜底，因此脚本内的相对路径跟随 executor 当前所在的项目。
- **输出截断按设计有损。** 超过 stdout 50 KB 或 stderr 10 KB 之后，尾部被替换为字节数标记；打印大表格的脚本只会得到被截断的版本。
- **报告依赖信封。** 如果解释器在包装器打印信封之前失败，就没有可解析的结构化输出；runner 把原始 stderr 作为错误回传，stdout 可能为空。
- **RPC token 不是跨用户边界。** 监听器现在要求一次性 token，因此读不到它的本机进程既无法调用工具，也无法完成请求。但 token 经由子进程环境传递，因此任何能在脚本短暂生命周期内读取 `/proc/<pid>/environ` 的*同用户*进程仍可恢复它；该 token 防的是无关的本机进程，而不是同用户攻击者。监听器也仍然只绑 loopback，且只存活于单个脚本的执行期间。

## 🧯 失败模式

| 失败 | 可观察表现 | 降级行为 |
|------|------------|----------|
| 预算耗尽 | `status: "budget_exceeded"`，错误中点名 `PTCCallBudgetExceeded` | 后续调用持续失败；脚本可以捕获该错误，父回合仍会收到部分输出 |
| 墙钟超时 | `status: "timeout"`，`exit_code` 为 SIGKILL 导致的负值 | 进程组已死；在截断上限内捕获部分 stdout 与 stderr；父回合照常继续 |
| `required` 但沙箱不可用 | `status: "sandbox_unavailable"`，错误点名 `SANDBOX_POLICY=required` | 在派生子进程之前即拒绝该次运行；父回合收到可操作提示：安装 bubblewrap / 设置 `SANDBOX_POLICY=auto` |
| 输出截断 | `output` 或 `error` 以 `...[truncated N bytes]` 结尾 | 脚本已完成；只有回传给模型的那一份被裁掉 |
| 工具错误 | RPC 响应 `{"ok": false, "error": "TypeError: ..."}` | stub 抛 `RuntimeError`；脚本可以捕获，未捕获者落入信封的 `error` |
| 导入被拒 | `ImportError: import of 'os' is not allowed in PTC` | 脚本可以捕获；未捕获者落入信封的 `error` |
| RPC 断开 | stub 抛 `RuntimeError: PTC RPC connection closed before a response arrived` | 服务返回 `accept` 并继续服务重连的子进程；不重试的脚本以错误信封失败 |
| 未知工具名 | RPC 响应 `{"ok": false, "error": "unknown tool: ..."}` | 调用被拒且不消耗预算，脚本可以回退到其它工具 |
| 解释器级失败 | 没有信封；原始 stderr 成为 `error`，`status: "error"` | stdout 可能为空；模型看到的是解释器自己的消息，而不是结构化报告 |

## 🗺️ 测试地图

| 领域 | 测试 |
|------|------|
| 工具面：身份、白名单求交、绑定会话、防递归 | `tests/agent/tools/ptc/test_tool.py` |
| stub 生成：对照真实 schema 的签名匹配、注入参数排除、本地辅助函数 | `tests/agent/tools/ptc/test_stub_generator.py` |
| RPC 协议：loopback 拒绝、JSON 往返、预算、工具错误、重连、停止 | `tests/agent/tools/ptc/test_rpc_server.py` |
| RPC token 握手：正确 / 缺失 / 错误三态，拒绝时立即关闭连接 | `tests/agent/tools/ptc/test_rpc_auth.py` |
| 沙箱策略映射：后端包装、`required` 拒绝、`auto` 降级并恰好一条警告、`off` | `tests/agent/tools/ptc/test_sandbox_integration.py` |
| runner 加固：每次运行的 token 唯一性、生成的 stub 文件不含 token、子进程 argv 被后端包装、唯一那条降级警告 | `tests/agent/tools/ptc/test_runner_hardening.py` |
| 子进程：端到端工具调用、受限 builtins、导入门、超时击杀、截断、环境清洗、临时目录清理 | `tests/agent/tools/ptc/test_runner.py` |
| 角色网格：executor 注入、其余四个角色、提示词指引、主注册表隔离 | `tests/agent/tools/ptc/test_integration.py` |
| 重放 calls_log：成功、工具异常、错误结果、预算失败、JSON-safe 预览 | `tests/agent/tools/ptc/test_calls_log.py` |
| 重放查找：唯一/无/歧义/嵌套/symlink/非法/超大 | `tests/agent/tools/ptc/test_replay_scripts.py` |
| 重放编译：JSON 契约、静态校验、重试 | `tests/agent/tools/ptc/test_compiler.py` |
| skill-review 编译交接：owning skill、skip、禁用开关、trajectory 回退 | `tests/agent/middlewares/test_skill_review_ptc_compile.py` |
| PTC todo 合成：trajectory 窗口、LIFO 归属、畸形/读失败 fail-open | `tests/agent/middlewares/test_ptc_todo_synthesis.py` |
| spawn 预跑：executor gate、成功跳过、schema miss、React 进度 | `tests/agent/tools/subagent/test_ptc_prefill.py` |
| 密闭重放端到端：skill 脚本经真实 PTC 子进程 + prefill 执行 | `tests/full/test_ptc_replay_e2e.py` |
| 真实 LLM 端到端：executor 子代理选择 `execute_code` 并经 RPC 读取文件 | `tests/agent/tools/subagent/test_ptc_executor_e2e.py` |

PTC 测试套件运行在密闭分组（`unit`、`integration`、`module`）中。端到端文件是唯一的 `llm_e2e` 测试：默认反选，在专用的真实 LLM 作业中运行，验证真实的模型路径——子代理必须调用 `execute_code`，捕获的信封必须报告已派发 RPC 调用，且打印的行数必须与测试时从文件现算的行数一致；由于沙箱内没有 `open`，不经过 `read_file` 就无法产出这个数字。

## 🔗 相关文档

| 页面 | 覆盖内容 |
|------|----------|
| [子代理设计](../subagent/README.zh.md) | 两轴角色模型（深度角色 × 功能角色），以及 `execute_code` 为何仅归 executor |
| [子代理系统 README](../../agent/tools/subagent/README.zh.md) | 运行时与 API 参考：spawn 流水线、含工具清单的角色表与注册表行为 |
| [工具沙箱](../sandbox/README.zh.md) | 环境清洗，以及 `terminal`、`python_repl` 与 PTC 的 `execute_code` 所解析的 OS 原生隔离——包括 PTC 继承的 `auto` 降级与 `required` 拒绝 |
