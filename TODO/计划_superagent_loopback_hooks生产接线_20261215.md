# 计划：superagent loopback hooks 生产接线

- 日期：2026-12-15
- 状态：**待评审**
- 来源：`TODO/计划_专家团队工单与会议身份可追溯_20261215.md` P1-4 的前置确认结论。该计划只补身份可追溯，不实现 hooks 本体，按附录 A 另立本计划。
- 风险等级：**中** —— 涉及 `/internal/superagent/*` 十二个端点的真实后端实现；loopback 路由已存在且有 fake hook 测试，新增的是生产注册点与真实调用链。

## 0. 现状与证据

`server/trigger/http/superagent.py` 已实现十二个 loopback 端点，但全部通过 `_hooks` 字典分发；没有 hook 时 `dispatch()` 返回 `{"ok": True, "handled": False}`。

全仓库 `register_hook(` 命中仅在测试中：

- `tests/superagent/test_sherry_integration.py:37`、`:66`、`:68`、`:70`
- `tests/superagent/test_spike_http_loopback.py` 仅设置反向 `set_outbound_hook`

因此生产进程启动后，`superagent/executor/sherry.py` 发出的 `spawn` / `cancel` / `session.*` 请求都会落到 `handled: false`，工单不会真正派工。身份字段 `label=ticket.id` 已经写在请求里，但链路末端未接。

## 1. 目标

1. 在 Sherry 服务启动时注册十二个生产 hook，使 `/internal/superagent/*` 在生产返回 `handled: true`。
2. spawn hook 将工单请求接到 `spawn_subagent_direct`，并返回真实 `run_id`；`label` 继续承载 ticket id。
3. cancel hook 接到现有级联 kill；`session.*`、`jobs`、`trajectory` 接到现有状态/账本读取。
4. 保留 fake hook 测试能力，但新增真实注册后的端到端验证。

## 2. 端点映射

- `spawn` → `spawn_subagent_direct(requester_session_key=payload["requester_session_key"], label=payload["label"], functional_role_hint=payload["functional_role"], model=payload["step_model"], run_timeout_seconds=payload["run_timeout_seconds"], ...)` → `{"run_id": run.run_id}`（从 `register_run` 返回值取）。
- `cancel` → `agent/tools/subagent/control/kill.py::kill_subagent_run_with_cascade`（与 WS stop 同款用法）。
- `session.ensure` / `session.exists` / `session.inject` / `session.heal` / `session.add_messages` / `session.truncate` → 消息存储 `context_engine/store/core.py` 与 `agent/state_port.py`。
- `session.state` / `session.jobs` / `session.kill_job` / `session.trajectory` → `runtime/session` 状态与 `server/service/stream/trajectory` 账本。

方向合法：hook 在 server 侧注册，server 已有 import agent 的先例（`server/trigger/channels/core.py` 引入 `agent.security.pii`）。

## 3. 不做

- 不改变 `SpawnRequest` 的 `label` 契约（ticket id）。
- 不新增第十三号端点或新 ID 体系。
- 不在本计划内改前端或 UI。

## 4. 验收

```bash
uv run --no-sync pytest tests/superagent -q
uv run --no-sync lint-imports
uv run --no-sync basedpyright agent/ server/ superagent/ scripts/
```

真实进程手工验证：

```bash
curl -s -X POST localhost:8080/internal/superagent/session/ensure -H 'token: <gateway>' -d '{"session_key":"superagent-main"}'
sqlite3 src/data/registry.db "select json_extract(data,'$.label'), json_extract(data,'$.requester_session_key') from subagent_runs order by rowid desc limit 3"
# 期望：label=<ticket_id>；requester 为 superagent-main（ownership 不重写无 :main: 的键）。
```

完成定义：

- [ ] 启动后十二个 hook 均有生产注册点，缺 hook 的响应仍保持 fail-open 但测试覆盖。
- [ ] issue→Ticket→worker spawn 的 e2e 跑通，`run_id` 真实存在。
- [ ] `label` 与 `requester_session_key` 在 `subagent_runs` 中可查。
- [ ] 上述测试与静态门禁全绿。
