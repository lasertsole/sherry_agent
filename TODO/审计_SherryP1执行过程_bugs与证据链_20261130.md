# TODO：Sherry P1 执行过程 bug 与证据链（Todolist / TaskFlow 审计）

- 日期：2026-11-30
- 状态：**修复中**（2026-12-01）
- 关联会话：`e1eab6a8-453e-4355-8ac1-78b77c089505`
- 关联任务：用 dev HEAD 打包的桌面 Sherry 执行 Anon `plans/architecture.md` + `plans/phase-1-tone.md`
- 关联提交：Anon `ca21b52 feat(audio): migrate Anon audio layer to Tone.js by Sherry`
- 审计目标：确认 Sherry 是否用了 Todolist / TaskFlow，并把执行过程中暴露的 bug、误判和可复现证据链沉淀成可修项。

---

## 0. 结论摘要

| 问题 | 状态 | 严重度 | 归属 | 一句话结论 |
|---|---|---|---|---|
| F1：Todolist 使用情况 | 已查明 | — | — | **用了**，13 个 todo，最终全部 `completed` |
| F2：TaskFlow 使用情况 | 已查明 | — | — | **没用**；没有 `taskflow_*` 工具调用，所有 todo 的 `flow_id` / `step_id` 都是 `null` |
| B1：Reviewer #1 stale read 误判 | 待修 | **P1** | Sherry reviewer / 子代理 | reviewer #1 报告已删除文件仍存在，和真实文件系统冲突；Sherry 弃用并 respawn reviewer #2 后才通过 |
| B2：`terminal` 参数非法且不可修复 | 待修 | **P2** | 工具调用层 / 模型 | 2 次 `invalid_tool_call`，`commands` 不是合法 JSON 数组，`args_not_repairable` |
| B3：安全策略拦截后未立即换安全做法 | 待修 | **P2** | Agent 决策 / 工具提示 | `rm`、`sed -i` 多次被拦截，导致收尾阶段长时间停顿 |
| B4：`done` 被当成任务完成 | 待修 | **P2** | WS 协议 / 驱动脚本 | `done` 只代表单 turn 边界；reviewer 等待期间顶层没有最终完成信号，驱动误判 |
| B5：大内容 `write_file` 失败 | 待修 | **P3** | 文件工具 | 4 次大文件写入失败，Sherry 后续通过分块 / `patch_file` 恢复 |

> 重要边界：B1–B5 是 **Sherry 执行过程 / 工具链问题**，不是 Anon P1 代码 bug。

## 0.5 修法审查（2026-12-01）：回放日志后的修正

逐条用 E4/E5 回放后，B1/B2/B3/B5 的**归因或修法**需要修正（详见各节「已核实根因」）：

| 项 | 审计原判断 | 回放后的结论 |
|---|---|---|
| B1 | 怀疑文件搜索缓存陈旧（假设 A 较高） | **不是缓存**。reviewer 的 `read_file` 全部正确返回 `File not found`；翻供发生在**完成判官视图被 8000 字符截断 → CONTINUE → 整份重拟**时，最后一次重拟把 4 个 item 和 `verified` 一起翻掉 |
| B2 | 「裸字符串可安全解析就自动修复」 | **通用 `json_repair` 会修错**：实测把真实命令截断成 `…; echo` / `… grep -n` 并丢 `timeout`；只能用「commands 首键 + 尾部 `, "timeout": N}`」的定向规则 |
| B3 | 主要是 agent 没换安全做法 | 另有**两个真守卫 bug**：PathGuard 在 `root is None` 时把 inline Python 当相对路径解析到打包目录；hardline 拦截 `rm -f /abs` 属预期（**不要收窄**，会破坏已钉住的 `rm -rf /var/lib/mysql` 且让 `rm -f /etc/x` 失去守卫） |
| B4 | `done` 被当成任务完成 | `done` 语义正确；第二次误停是 **`sessions_yield` 等待期 323 s 无 WS 帧 + 驱动 60 s recv 超时** |
| B5 | 大内容写入失败 | 不是体积：字段名写错（`content` vs `text`）。`write_file` 的 JSON schema 被 golden 测试逐字节冻结，**不能加字段**，要用 `model_validator(mode="before")` 做别名 |

修复顺序也据此调整：B1（判官视图）→ B5（before validator）→ B3（PathGuard 命令筛查）→ B4（等待期 progress 帧）→ B2（定向 repair）。Anon P1 已独立验收：`pnpm test` 153/153、`pnpm build` 成功、浏览器播放和探针均正常。

---

## 1. 证据源

| 编号 | 证据源 | 用途 |
|---|---|---|
| E1 | `/home/honor/Desktop/project/sherry_agent/client/e2e/anon-test/ws-progress-phase1-tone.jsonl` | 首轮 WS 流，todo 首次创建、reviewer #1 spawn |
| E2 | `/home/honor/Desktop/project/sherry_agent/client/e2e/anon-test/ws-progress-phase1-continue.jsonl` | 续驱 WS 流，P1 主体实现、收尾、reviewer #2 |
| E3 | `/home/honor/Desktop/project/sherry_agent/client/e2e/anon-test/ws-final-phase1-tone.txt` | Sherry 文本输出，含 TaskFlow 建议原文 |
| E4 | `/home/honor/.local/share/com.ema-ai.agent/workspace/sessions/trajectory.db`，表 `trajectory_events` | 权威工具事件、错误事件、todo 状态、reviewer 子代理轨迹 |
| E5 | `client/e2e/anon-test/drive-phase1-tone-ws.py` / `drive-phase1-continue.py` | 驱动脚本的完成判定逻辑 |
| E6 | `/home/honor/Desktop/project/Anon/PHASE1_TONE_REPORT.md`、`README.md` | P1 产物与 Sherry 实现声明 |

复现用最小查询：

```python
import sqlite3

db = "/home/honor/.local/share/com.ema-ai.agent/workspace/sessions/trajectory.db"
sid = "e1eab6a8-453e-4355-8ac1-78b77c089505"
con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)

# 工具调用统计
for row in con.execute(
    "select summary,count(*),sum(is_error) from trajectory_events "
    "where session_id=? and kind='tool_end' group by summary order by 2 desc",
    (sid,),
):
    print(row)

# 错误事件
for row in con.execute(
    "select seq,ts,kind,summary,payload_json from trajectory_events "
    "where session_id=? and (is_error=1 or kind='invalid_tool_call') order by ts",
    (sid,),
):
    print(row)
```

---

## 2. Todolist / TaskFlow 事实链

### 2.1 Todolist：用了，13 项全部完成

WS 日志统计（E1 + E2）：

```text
terminal        91
patch_file      70
read_file       25
write_file      25
todowrite       12
terminal_bg      3
sessions_spawn   2
sessions_yield   1
```

后端 `trajectory_events` 统计（E4）：

```text
tool_end: terminal 95, patch_file 66, read_file 28, write_file 25,
          todowrite 13, sessions_yield 4, tool 3, terminal_bg 3,
          sessions_spawn 2, sessions_messages 1
invalid_tool_call: 2
```

从 `todowrite` 的 `tool_end.payload_json` 可解析出 13 条 todo：

| todo_id | 内容摘要 | 最终状态 |
|---|---|---|
| 1 | 读 `architecture.md` / `phase-1-tone.md` 和相关源码 | completed |
| 2 | 安装 `tone@^15.5.73` | completed |
| 3 | 写 `playbackPlan.ts` | completed |
| 4 | 写 `useTonePlayback.ts` | completed |
| 5 | 写 `useTonePreview.ts` | completed |
| 6 | 切换 5 个 `usePianoPlayer` 使用点 | completed |
| 7 | `/score` 切到 `useTonePlayback` | completed |
| 8 | 删除旧音频层文件 | completed |
| 9 | 跑 `pnpm test` + `pnpm build` | completed |
| 10 | 探测 Tone worklet 可用性 | completed |
| 11 | 记录包体积 / 首响基线 | completed |
| 12 | 更新 README / 报告 | completed |
| 13 | 系统自动插入的 `[VERIFY]` reviewer 验收项 | completed |

证据：E4 中 `tool_end` / `summary='todowrite'` 的记录，尤其：

- `2026-11-30T22:30:54.x`：todo 3–8 批量 completed
- `2026-11-30T22:48:32.x`：todo 9–12 批量 completed
- `2026-11-30T22:58:25.855`：todo 13 completed

### 2.2 TaskFlow：没有使用

证据链：

1. E1/E2 中没有 `taskflow_flow` / `taskflow_step` / `taskflow_*` 的 `tool_start`。
2. E4 的 `tool_end.summary` 统计里没有任何 `taskflow_*`。
3. 13 条 todo 记录全部是：

```json
{
  "flow_id": null,
  "step_id": null,
  "plan_ref": null
}
```

4. E3 第 482–487 行只是自动插入 todo 的建议文本：

```text
Declare dependencies with taskflow_step(action='run_task', ..., depends_on=[...]); ...
Run the verification itself with parallel TaskFlow whenever possible ...
```

结论：**系统提示 Sherry 尽量使用 TaskFlow，但 Sherry 没有执行。** 它实际采用的是 `todowrite` + `sessions_spawn` + `sessions_yield` 的 reviewer 子代理模式。

待决策：

- 如果允许 agent 自由选择编排方式：当前行为可接受，无需改。
- 如果期望长任务强制 TaskFlow：需要把“建议”升级为硬门禁，例如在 VERIFY todo 中要求 `flow_id != null` 才允许 completed。

---

## 3. Bug 明细与证据链

## B1. Reviewer #1 stale read 误判（P1）

### 现象

Reviewer #1 报告“已删除的旧文件仍然存在”，与父会话的 `ls` / `find` 结果以及 reviewer #2 的结论冲突。Sherry 最终把 reviewer #1 判定为 stale read 并弃用。

### 证据链（全部来自 E4）

| 时间 | seq | 事件 | 证据 |
|---|---:|---|---|
| 22:48:42.761 | 12596 | `sessions_spawn` | 生成 reviewer #1：`agent:main:subagent:f6c75687-bbb3-433d-a26a-f978566411f1` |
| 22:48:46.520 | 12600 | `todowrite` | todo #13 置为 `in_progress`，`subagent_id` 指向 reviewer #1，`flow_id=null` |
| 22:49:24.507 | — | reviewer #1 轨迹 `compact` | `messages_before=253, messages_after=3, reason=context_limit, trigger=T2, route=compact_only` |
| 22:54:09.965 | 12610 | `sessions_yield` | `All subagents have completed. Their results have been delivered to you.` |
| 22:54:16.725 | 12724 | `terminal` | 父会话 `ls` 显示 `usePianoPlayer.ts` 等旧文件不存在 |
| 22:54:26.721 | 13000 | `sessions_spawn` | 重新生成 reviewer #2：`agent:main:subagent:61ffd4c1-9578-4c40-921b-31b4a0532e0a` |
| 22:54:29.540 | 13004 | `todowrite` | todo #13 再次 `in_progress`，metadata 出现 `"verify_respawns": 1` |
| 22:55:04.087 | — | reviewer #2 轨迹 `compact` | `messages_before=112, messages_after=3`，同样发生 compact |
| 22:58:16.746 | 13012 | `sessions_yield` | 第二轮 reviewer 完成 |
| 22:58:21.051 | 13176 | `sessions_messages` | reviewer #2 返回 `verified=true`、`intent_match=true`、`intent_deviations=[]`，T7a 确认六个旧路径全部 ABSENT |
| 22:58:25.855 | 13293 | `todowrite` | todo #13 completed，notes 明确写：`Reviewer #1 was discarded because it reported stale existence of deleted files contradicted by ls/find (stale read).` |

### 推断链

```text
reviewer #1 报旧文件仍存在
  → 父会话用 ls/find 复核：文件已不存在
  → reviewer #1 判定与真实文件系统冲突
  → respawn reviewer #2（verify_respawns=1）
  → reviewer #2 用 search_files 0 命中 + read_file "File not found" 判定 ABSENT
  → 父会话记录 stale read 并 completed todo #13
```

### 已核实根因（2026-12-01 回放，见 §0.5）

1. reviewer 的 `read_file` 结果**正确**：6 个旧文件全部 `File not found`（child checkpoint #206/207/209/210/212/213）；
   草稿 #241/#249/#251 都是 `verified: true`、10/10 items 通过。
2. 完成判官的输入被 `MAX_INLINE_TEXT_CHARS = 8000` 截断（`completion_judge.py:87`），草稿是
   10,178 / 10,663 / 11,323 字符 → 判官看到**半个 JSON** → 判 CONTINUE 并要求整份重拟。
3. 最后一次重拟缩到 **6,352 字符（< 8000）** 并被接受，但 T1/T7/T8/T10 和 `verified` 一起被翻成 false
   —— 父会话据顶层 `intent_deviations` 丢弃 reviewer 并重跑。

排除：文件缓存（结果正确）、compaction（压缩后仍正确读到 File not found）。
`compact` 只说明 reviewer 的静态验证把上下文用满了，不是翻供的原因。

### 影响

- reviewer 可能错误重开已完成 todo。
- 自动化验收会浪费一轮 reviewer 时间（本例约 5 分 23 秒等待 + 3 分 49 秒重跑）。
- 用户从 UI 看到 reviewer 一会儿失败一会儿通过，会产生困惑。

### 修复任务

- [x] `completion_judge.py`：判官视图改为 JSON-aware —— 可解析的 JSON 保留全部 key/item id，只截断 evidence 字符串并重新序列化（或对可解析 JSON 使用 24k 存储上限），绝不把合法 JSON 截成半截。
- [x] 判官 prompt 增加一条：响应已是合法 JSON 且覆盖全部 item 时必须判 DONE，禁止要求整份重发。
- [ ] 可选：重拟后对比前后 verdict，item 翻转必须给出新证据。
- [ ] （删掉）「reviewer 必须附父会话 fresh ls/find」：reviewer 是子代理，`terminal` 被沙箱拒绝，这条不可实现，除非先修子代理执行权限。

### 验收标准

- 构造一个“reviewer 报告文件存在、实际不存在”的回放用例，父会话不得据此重开 todo。
- reviewer #2 使用 fresh fs evidence 时，todo 可以正常 completed。
- 连续 10 次删除文件后，reviewer 的 exists/absent 判断与真实文件系统一致率 100%。
- 现有 DeepSWE / DevBench orchestration 测试不回归。

---

## B2. `terminal` 参数非法且不可修复（P2）

### 现象

Sherry 两次生成了非法 `terminal` 工具调用，`commands` 参数不是合法 JSON 数组，工具层标记为 `args_not_repairable`。

### 证据（E4）

**第一次**

```text
ts: 2026-11-30T22:04:55.266
turn_id: 8a21dda63c574664af709f6bb9b1c907
seq: 886
kind: invalid_tool_call
error: args_not_repairable
args_preview:
{"commands": cd /home/honor/Desktop/project/Anon && cat package.json | sed -n '14,32p'; echo "=== try 15.5.73 ==="; ... , "timeout": 240}
```

**第二次**

```text
ts: 2026-11-30T22:05:52.506
turn_id: cccb07133e594360834d1cf568e75046
seq: 30
kind: invalid_tool_call
error: args_not_repairable
args_preview:
{"commands": cd /home/honor/Desktop/project/Anon && grep -n "tone" package.json; node -e "..."; ... , "timeout": 150}
```

### 修复任务

- [x] `repair.py` 增加**定向**规则：形状为 `{"commands": <原文>, "timeout": <数字>}`（commands 首键、尾部 `, "timeout": N}`）时，用 `json.dumps` 转义重建，命令字节不变。**不要**接入通用 `json_repair`——实测会把真实命令截断成 `…; echo` / `… grep -n` 并丢 `timeout`（`commands` 本来也接受 `str` 并自动包成 list）。
- [ ] prompt / tool schema 示例中强调 `commands` 必须是字符串数组。
- [x] 加测试用例：非法 `commands` 字符串 → 要么修复，要么返回可操作错误，不得静默失败。
- [ ] 在轨迹里记录 `invalid_tool_call` 对应模型输出片段，方便定位是模型格式问题还是序列化 bug。

### 验收标准

- 下一次同类长任务中 `args_not_repairable` 为 0。
- 构造 malformed args 测试时，agent 能在同一 turn 内改正并继续。

---

## B3. 安全策略拦截后未立即换安全做法（P2）

### 现象

Sherry 多次用 `rm` / `sed -i` 执行清理或修改临时脚本，被 hardline / PathGuard 拦截；其中一次导致收尾阶段长时间停滞。

### 证据（E4 + E2）

| 时间 | seq | 拦截结果 | 原始命令摘要 |
|---|---:|---|---|
| 22:08:45.374 | 12448 | `Blocked: unsafe command.` | `rm -v app/composables/audio/pianoVoice.ts ...` |
| 22:24:43.126 | 11302 | `Hardline blocklist: ... rm -f ...` | `cd /tmp && rm -f /tmp/webkit-probe.json && timeout 35 xvfb-run ...` |
| 22:34:00.396 | 3784 | `PathGuard: rejected terminal(...)` | `cd /tmp && sed -i 's/3500/3600/g' /tmp/anon-probe4.cjs && ...` |
| 22:38:04.400 | 6922 | `PathGuard: rejected terminal(...)` | `cd /tmp && sed -i 's/3600/3700/g' /tmp/anon-probe4.cjs && ...` |

补充：

- 22:24:43 的 hardline 拦截是该 turn 的最后一个工具事件，随后 WS 只收到 `done`，实际收尾没完成；我后续不得不再续驱。
- `rm -f` 被明确提示：`Do NOT retry this command, do NOT rephrase it...`，但 agent 没有立即切换到 Python `unlink()` / `mv`。
- `sed -i` 在 `/tmp` 下被 PathGuard 当成越界修改，原因是命令中内联 Python 路径被误判为 sherry 源码路径。

### 已核实根因（2026-12-01 回放）

- **PathGuard 误判**：被拒“路径”是 `…/sherry-backend/_internal/json;d=json.load(open(/tmp/webkit-probe.json));…` —— `_bare_path_tokens` 把去引号后的 inline Python 当相对路径，`root is None` 时又退回 `ROOT_DIR`（打包目录），于是判成「sherry 自己的源码」。
- **hardline 拦截 `rm -f /abs` 是预期行为**：`tests/agent/middlewares/humanInTheLoop/test_hitl_integration.py:54` 钉住了 `rm -rf /var/lib/mysql`；收窄会同时让 `rm -f /etc/x` 失去守卫（`DANGEROUS_PATTERNS` 只覆盖 `-r/-rf`）。**不要收窄 hardline**。
- 产品**已有**合规删除路径：`patch_file` 的 `*** Delete File`（`patch_file.py:109/142`），只是提示与拒绝文案没指向它。

### 修复任务

- [x] `_bare_path_tokens` 按 `;()&|` 切分；命令行筛查在 `root is None` 时跳过相对 token 解析（绝对路径与 `/etc` 凭证筛查保留）。
- [ ] 在 terminal guard 的拒绝响应中附带安全替代建议：
  - 删除：用 `pathlib.Path.unlink()` 或 `write_file` / `patch_file` 明确处理；
  - 文本替换：用 `patch_file`，不要用 `sed -i`；
  - `/tmp` 脚本：优先写到项目 `.sherry/` 或 session private temp。
- [ ] prompt 中加入规则：`rm`、`rm -f`、`sed -i` 不是首选；删除文件优先用工具层 API。
- [x] PathGuard 对 heredoc / 内联 Python 命令的误判路径做一次专项排查。
- [ ] agent 被 guard 拒绝后，必须在同一 turn 内换安全做法，不能把未完成的清理留给下一轮。

### 验收标准

- 构造 `rm -f` 请求，agent 在一次工具拒绝后改用安全方式完成，不重复同一命令。
- `sed -i` 类修改被拒绝后，agent 改用 `patch_file` 成功。
- 收尾阶段不再因为临时文件清理产生额外 turn。

---

## B4. `done` 被当成任务完成（P2，助手侧驱动 + WS 协议）

### 现象

首轮驱动把第一个 `done` 当成整个 P1 完成并退出，实际只完成了读源码和安装 tone。后续续驱才发现主体实现还没开始。收尾时 reviewer 子代理等待期间，顶层也没有最终完成标记，导致我的驱动脚本在 22:52 左右被误停；Sherry 实际在 22:58:51 才正常 `turn_end`。

### 证据

1. E5 `drive-phase1-tone-ws.py:7`：

```text
stop on done/generation_done/stopped.
```

2. E5 `drive-phase1-tone-ws.py:151-153`：

```python
if event in ("done", "generation_done", "stopped"):
    print(f"[{now()}] turn finished: {event}", flush=True)
    break
```

3. E5 `drive-phase1-continue.py` 原 docstring 已经记录了这个问题：

```text
Fixes the first driver's bug: it exited on the first `done` frame, which is only
a single turn boundary, not task completion.
```

4. E4 收尾时间线：

```text
22:48:46  sessions_yield（等 reviewer #1）
22:54:09  sessions_yield 返回 All subagents have completed
22:54:26  sessions_spawn reviewer #2
22:58:16  sessions_yield 返回 All subagents have completed
22:58:25  todo #13 completed
22:58:51  turn_end，total_ms=1822898
```

### 修复任务

- [ ] WS 协议区分 `turn_done` 与 `task_done`；`done` 只表示 turn 边界。
- [ ] 在 `done` payload 中带 `is_final` / `todo_status` / `pending_subagents` 字段。
- [ ] 驱动脚本改为以“todo 全 completed + git/worktree gate + 显式 task_done”作为完成条件。
- [x] reviewer 等待期间给用户显示“reviewer 运行中 / 第 N 轮”，不要看起来像卡死。

### 验收标准

- 用同一 P1 回放，驱动不会在首个 `done` 退出。
- reviewer 等待 5 分钟以上时，驱动仍在线并持续记录事件。
- 只有 `task_done` 或全部 todo completed 时，驱动才打印最终 PASS。

---

## B5. 大内容 `write_file` 失败（P3）

### 现象

Sherry 多次尝试一次性写入较长文件，`write_file` 返回错误；后续通过分块或 `patch_file` 恢复。

### 证据（E4）

| 时间 | seq | 工具 | 结果 |
|---|---:|---|---|
| 22:09:00.422 | 12786 | `write_file` | `Error invoking tool 'write_file' with kwargs {'content': '...tests/toneSamples...'}` |
| 22:09:23.217 | 13550 | `write_file` | 同类错误，内容仍是 `toneSamples` 测试 |
| 22:12:04.333 | 18299 | `write_file` | 同类错误，内容是 `toneProbe.ts` |
| 22:18:33.008 | 7221 | `write_file` | 同类错误，内容是 Playwright 验收脚本 |

### 已核实根因（2026-12-01 回放）

不是体积：`FormattedWriteFileInput` 的字段是 `text`（`write_file.py:71`），模型发的是 `content` + `file_path`
→ pydantic `text: Field required`，被 LangChain 包成泛化错误。该 schema 被
`tests/agent/tools/test_tool_schema_goldens.py:28-49` **逐字节冻结**，不能加字段。

### 修复任务

- [x] `FormattedWriteFileInput` 加 `@model_validator(mode="before")`：`text` 缺失而 `content` 存在时映射过去（JSON schema 不变，golden 断言不动）。
- [x] 两者同时出现且不一致时给出明确说明（以 `text` 为准）。
- [x] 补一条单测：`{"file_path": …, "content": …}` 能写成功。

### 验收标准

- 大文件写入错误能被 agent 一次识别并自动改用分块。
- 同类任务中因 `write_file` 过长导致的失败次数下降为 0 或 1。

---

## 4. 非 bug 观察（不要误修）

| 观察 | 判断 |
|---|---|
| reviewer #1 和 #2 都发生 `compact` | 与 stale read 时间相关，但尚未证明因果；不要直接把 compact 当作根因修掉 |
| Chromium 探针里 20× 压缩整曲 1989/2358 | 压力伪影；1× 原速 WebKitGTK / Chromium 均 2358/2358，不是 P1 功能 bug |
| `pnpm add tone` 第一次解析到 15.1.22 | 包管理解析问题；Sherry 显式安装 `^15.5.73` 后实际版本 15.5.73，已解决 |
| `/score` 顶部 nav 与工具栏视觉重叠 | 旧截图已存在，非 P1 回归 |
| TaskFlow 未使用 | 当前只是 VERIFY todo 的建议，不是硬要求；是否算问题取决于产品约束 |

---

## 5. 建议修复顺序（2026-12-01 修正）

1. **B1 判官视图**（JSON-aware）：它污染的正是验收结论。
2. **B5 `content` 别名**（before validator，不动 golden）。
3. **B3 PathGuard 命令筛查**（`root is None` 跳过相对解析 + 分词）。
4. **B4 等待期 progress 帧**（`sessions_yield` 期间不能 323 s 静默）。
5. **B2 定向 repair 规则**（不用通用 `json_repair`）。
6. **F2 TaskFlow**：先决定是“允许不用”还是“强制使用”，再决定是否加门禁。

明确不改：收窄 hardline、全局改 `MAX_INLINE_TEXT_CHARS`、通用 `json_repair`、要求 reviewer 跑 `ls`。

---

## 6. 当前状态

- Anon P1 产物已验收并提交推送：`ca21b52`
- 本 TODO 仅记录执行过程 bug 与证据链，**未修改 Sherry 代码**
- 若后续开始修，请在本文件顶部把状态改为：`修复中`


## 7. 修复进度（2026-12-01）

已完成（均带测试）：

| 项 | 改动 | 测试 |
|---|---|---|
| B1 | `completion_judge._clip_response_for_judge`：可解析 JSON 逐级缩短字符串值后重新序列化（全部 key/item id 保留），非 JSON 保持前缀截断；判官 prompt 明确「完整 JSON 不再要求重发」 | `test_completion_judge.py`：10 kB verdict 到判官手里仍是**合法 JSON**且 10 个 item id 齐全；prose 仍前缀截断 |
| B2 | `repair.py::_quote_commands_with_timeout`：`{"commands": <原文>, "timeout": N}` 定向转义重建（命令字节不变），命令内出现第二个 `"k":` 时拒绝；未接入通用 `json_repair` | 用 Anon 两份**真实** payload 断言逐字节还原；含拒绝用例 |
| B3 | `_bare_path_tokens` 按 shell 分隔符切分；`_screen_command_paths` 在 `root is None` 时对相对 token 只做 hard-floor（凭证/系统路径）检查、不再按 ROOT_DIR 做 self-path 判定（绝对路径与 `/etc` 筛查保留） | `test_command_path_screen.py`：inline Python 不再被误判；`/etc/shadow` 仍拦截；原 13 例全绿 |
| B4 | `sessions_yield` 等待拆成 `min(interval, remaining)` 分片，每 15 s 推一帧 `subagent_wait`（含 pending / waited_s，走 `hooks.WS_PUSH`，失败不打断等待） | `test_sessions_yield_pending.py`：等待期确有帧、超时文案不变 |
| B5 | `FormattedWriteFileInput` 的 `content`→`text` before-validator（JSON schema 不变） | 新文件 `test_write_file_content_alias.py` + `test_tool_schema_goldens.py` 仍绿 |

未做（有意）：收窄 hardline（会破坏 `rm -rf /var/lib/mysql` 的钉住用例并让 `rm -f /etc/x` 失守）；给 `done` 加 `task_done`（先由 progress 帧覆盖，协议字段待产品决定）；驱动脚本的完成判定（在用户脚本里，不在本仓库）；「reviewer 必须附父会话 ls」（子代理无 terminal，不可实现）。
