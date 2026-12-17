# 计划：superagent / 专家会议 / 专家团 成熟度与接线审计

- 日期：2026-12-15
- 对象：`superagent/`、`agent/meeting/`、`agent/tools/expert_registry.py` + `team_registry.py`
- 结论先行：**三者都不是空壳**，都有真实代码 + 存储 + 路由注册 + 测试。问题不是“没实现”，而是“成熟度自评过时 / 接线不完整 / 入口缺失 / superagent dormant 待激活（已决策保留，见 D1）”
- 直接实现判定：docstring 更正、接线文档化、dead-code 标注可直接做；superagent 去留与 meeting agent-tool 入口需决策

## 审核结论（已核对）

| 子系统 | LOC | 测试 | 路由注册 | 入口 | 成熟度 | 问题 |
| --- | --- | --- | --- | --- | --- | --- |
| **superagent** | 10,037 | `tests/superagent/{core,executor,panel,sources}` | ✅ `server/trigger/http/__init__.py:56` 注册 `/internal/superagent/*` | `python -m superagent` side-process（手动）；agent 侧 outbound hook **未接线**（只 subagent registry 有 label 引用） | 代码完整 + 测试齐 | **dormant**：`sherry.jsonc` `enabled=false` 默认 off；server/fleet 无启动逻辑；outbound hook 空。**已决策保留并激活（D1）** |
| **专家会议**（agent/meeting） | 2,021 | `tests/agent/meeting/` 8 文件（flow/compaction/conclusion/interrupt/persistence/selector/log_scope） | ✅ `http/__init__.py:39` meetings + `ws/__init__.py` meeting_ws | **仅 server REST**：`meetings.py:123 run_meeting_handler → agent.meeting.flow.run_meeting`；**无 agent 工具入口**（LLM 不能直接发起会议） | 功能完整、WS 流、测试齐 | `flow.py` 自标“spike, plan phase 1 MVP”但实际已全接线；无 LLM 工具触发 |
| **专家团**（expert_registry + team_registry） | 163 + 226 | 9+ 文件（`test_expert_registry`/`test_team_registry`/`test_expert_dispatch`/`test_expert_run_identity`/`test_expert_tool_policy`/`test_expert_window_clamp`/`test_session_expert_bridge`/`test_expert_context`/`test_team_scope`） | ✅ `http/__init__.py:40` experts CRUD（GET/POST/PUT/DELETE） | TaskFlow `taskflow_dispatch.py:203 _resolve_expert`（step `expert:<name>` → load_expert 合并 persona+skills）+ meeting 入座 + `session/from_expert.py` | 配置层 + CRUD + 被消费 | `expert_registry.py` docstring 写“Spike scope: CRUD later — tests write JSON directly”，但 CRUD 路由**已实现**——docstring 过时 |

## 直接可做（不需决策）

### A1 更正过时 docstring
- `agent/tools/expert_registry.py:8-10`：删/改“CRUD API and management UI are later phases — tests write the JSON directly”，改为“CRUD 经 `server/trigger/http/experts.py` 提供（GET/POST/PUT/DELETE /experts）；管理 UI 待定”
- `agent/meeting/flow.py:1`：把“(spike, plan phase 1 MVP)”改为反映现状——“meeting discussion loop; server REST + WS wired; tests in tests/agent/meeting/”
- `agent/tools/team_registry.py`：确认 docstring 与实现一致（已较准，检查即可）
- 测试：`tests/scripts/test_doc_drift.py`（新）——断言这三个 docstring 不再含“spike/phase 1/later phases”过时词，防回退
- 验收：docstring 与代码现状一致

### A2 接线清单文档化
- 在 `wiki/`（或 AGENTS/）补一节“superagent / meeting / expert-team 接线图”，明确：
  - superagent：side-process，靠 `/internal/superagent/*` 与 Sherry 通信；**当前 outbound hook 未接线**（agent 不主动推事件给 superagent）
  - meeting：入口是 server REST `/meetings`（`run_meeting_handler`）+ WS `/meetings/ws`；**LLM 无工具入口**
  - 专家团：配置层，TaskFlow step 的 `expert:<name>` 字段触发 `_resolve_expert`；meeting 按名入座
- 验收：一张图说清“谁从哪进、谁调谁”

### A3 superagent dormant 标注（激活前 interim）
- 决策已定：superagent 保留并激活（见 D1）。激活落地前，在 `superagent/__init__.py` 或 `README` 顶部加 interim 说明：“side-process，`sherry.jsonc` `superagent.enabled` 默认 off；启用后由 server supervisor 拉起（见 D1-S2）；当前 outbound hook 未接线（见 D1-S3）”
- `scripts/checks/check_dead_config_keys.py` 已扫 superagent——确认它是否在 dead-config 基线里；若在，激活落地后从基线移除
- 验收：读代码者一眼知道 superagent 是“默认 off、可激活”，不是 dead code

## 需决策（写进计划但标决策点）

### D1 superagent：保留并激活（决策已定：必须留）
- 决策：**保留，不下线**。目标是从 dormant → 可激活。`sherry.jsonc:156` 已有 `"superagent": {"enabled": false, "port": 3082}` 开关与端口，`server/trigger/http/superagent.py` 有 `set_events_url`/`emit_event`/`dispatch` loopback 面，`superagent/index.py` 是组合根（Store+Engine+2s passes+degraded 模式 Sherry 不可用时不丢 Trigger）。激活路径：
- **S1 master switch 接线**：`superagent.enabled=true` 时，server 启动调 `set_events_url("http://127.0.0.1:<port>")`，并把 agent 事件生产者接到 `emit_event`
- **S2 side-process 自动启动**：`server/__main__.py`（或 fleet cell 启动）在 `enabled=true` 时用 supervisor 拉起 `python -m superagent`，监听 port 3082；退出时清理
- **S3 outbound hook 接线**：agent 事件生产者（`agent/trajectory_events.py` 或新增 superagent 专用 producer）在关键事件（任务完成、step 状态、子代理结束）调 `server.trigger.http.superagent.emit_event`；`emit_event` 已 fail-open（`_events_url` 未设返回 False）
- **S4 degraded 模式验证**：superagent 不可用时 Sherry 不崩——`index.py` 已声明 degraded 模式（Trigger 仍落 Store），需 e2e 验证 Sherry 侧也 fail-open
- **S5 e2e 测试**：`tests/superagent/executor/test_sherry.py` 已存在，扩成“起 superagent + Sherry loopback，round-trip 一个事件，断言双方状态一致”
- 工作量：中（S1/S3 接线为主，S2 supervisor 中等，S4/S5 验证）
- A3 的 dormant 标注作为**激活前的 interim**：激活落地前保留标注，落地后改为“enabled 开关控制，默认 off”

### D2 专家会议是否加 agent 工具入口
- 现状：meeting 只能从 server REST/WS 发起（前端按钮或外部 API），LLM 不能在对话中自主发起
- 选项：加一个 `start_meeting`/`convene_experts` 工具让 LLM 触发；或保持 server-only（LLM 不主动开会）
- 若加：新工具调 `run_meeting`，经 HITL 挂起等用户确认参与者；工作量中
- 本计划标决策点

### D3 专家团定位澄清
- 专家团是**配置层 + TaskFlow 绑定**，不是独立 panel 编排引擎。“panel 模式”实际由 TaskFlow step 的 `expert:<name>` 实现（每步派给一个专家 subagent），没有独立的“多专家同台讨论”面板——那是 meeting 的职责
- 行动：在文档里明确“专家团 = 定义存取 + TaskFlow 单专家绑定；多专家同台 = meeting”，避免概念混淆
- 工作量：小（文档），无需改码

## 顺序
```text
A1（docstring 更正）+ A2（接线图）+ A3（dormant 标注）—— 可立即做
D1/D2/D3 —— 决策后各自成子任务
```

## 端到端验收
1. `expert_registry.py` / `flow.py` docstring 不再含过时“spike/CRUD later”字样；`test_doc_drift.py` 防回退
2. 接线图存在且准确（superagent dormant、meeting server-only、专家团 TaskFlow 绑定）
3. superagent 顶部有 dormant 说明
4. D1/D2/D3 各有明确决策记录（激活/下线/保留；加工具/不加；定位澄清）

## 风险
- A1 docstring 改动需同步检查是否被测试断言引用（grep “spike”/“phase 1” 在 tests/）
- D1 激活会拉起 side-process + 接 outbound hook：需确保 `enabled=false` 时零副作用（现状），`enabled=true` 时 supervisor 生命周期与 Sherry 退出同步；`emit_event` 已 fail-open，superagent 不可用不阻断 Sherry
- D2 加 agent 工具会引入“LLM 自主开会”的新行为面，需 HITL 把关（会议有副作用：多 subagent 派生、token 消耗）
- 本审计不改功能代码，只更正文档/标注，零运行时风险
