# 持久看板队列与跨卡信息共享

[English](README.md) · **中文** · [한국어](README.ko.md) · [日本語](README.ja.md)

看板层在 Sherry 现有 TaskFlow、Subagent 注册表、lane 系统和协调工具之上增加持久化、跨会话的任务队列。**卡**就是 `kanban_tasks` 的一行；board worker 通过正常的 `spawn_subagent_direct` 路径执行这张卡。

## 概览

| 组件 | 作用 | 存储 / 入口 |
| --- | --- | --- |
| 看板任务队列 | 跨会话、人工创建、带依赖的任务卡 | `registry.db` 中的 `kanban_tasks` / `kanban_dependencies` |
| 看板事件 | 评论、附件、生命周期审计 | `kanban_events` |
| Board Dispatcher | 原子 claim + 复用现有 spawn | `agent/tools/board/dispatcher.py` |
| 任务附件 | 跨卡产物路径交接 | `task_attachments` + `board_attachments/` |
| Worker 上下文 | 有界的父卡/评论/附件交接 | `agent/tools/board/context.py` |

列为 `queued`、`running`、`blocked`、`done`、`cancelled`（`ready` 由状态推导，不落库）。`running` 只允许内核写入；人工可以把 blocked 卡重新入队，或取消 queued/blocked 卡。

## 队列、作用域与 Dispatcher

- 所有 store/工具/HTTP 调用都必须带 `board_id`；worker 通过 `SubagentRunRecord.board_id` / `board_task_id` 绑定到自己的看板，跨看板访问会被拒绝。
- `dispatch_once` 用一条原子 SQLite `UPDATE` claim 已就绪的卡，然后调用 `spawn_subagent_direct`，传入 `functional_role`、可选 `expert_id`、`board_id` 和 `board_task_id`；任务文本前通过 `compose_board_task_prompt` 注入上下文。
- 并发和主机负载继续交给现有 `LaneManager` 与 load gate；不新增内存压力闸门、worker 心跳、PID 指纹或重试循环。
- 现有 subagent sweeper（`agent/tools/subagent/registry/sweeper.py::_do_sweep`）调用 `process_board_queue`：把运行中的卡与 `subagent_runs` / `task_flows` 对账，并派发就绪的 queued 卡。
- 卡进入 `done` 时，对账逻辑把有界的 `result` / `handoff` 快照写入 `kanban_tasks.metadata`；失败的 run 会把卡标为 `blocked`，等待人工重新入队。过期的未 spawn claim 会被回收，不会误伤仍有 live run 的卡。

## 跨卡上下文共享

`build_board_worker_context` 按顺序生成四段有界上下文：

1. `## Board Task` — board id、task id、标题；
2. `## Attachments` — 本卡持久化附件路径；
3. `## Parent task results` — 只包含状态为 `done` 的直接依赖，使用共享水位裁剪工具（每依赖 4 KB、总计 16 KB）；
4. `## Comments` — 本卡最新评论（20 条、每条 1 KB、总计 8 KB），随后是简短的 `## Board Coordination` 说明。

带 `flow_id` 的卡不会重复 TaskFlow 的 `## Upstream Results` 或 `## Input parameters`；flow 内交接仍由 TaskFlow 负责。

## 工具与 HTTP

| 面 | 操作 |
| --- | --- |
| 工具 | `board_create`、`board_list`、`board_move`、`board_dispatch`、`board_show`、`board_comment`、`board_attach` |
| HTTP | `GET/POST /board/tasks`、`GET/PATCH /board/tasks/:task_id`、`POST /board/tasks/:task_id/dispatch`、`POST /board/tasks/:task_id/comments` |
| 附件 | `board_attach` 把文件复制到 `<registry-db-dir>/board_attachments/<board_id>/<task_id>/`（单文件 25 MB、每次 20 个文件），并更新 `metadata["artifacts"]` |

`board_comment` 只写一条 `kanban_events` 评论，绝不修改卡状态。`board_show` 只读，返回同 board 的卡详情、评论、父卡摘要和附件路径。评论和卡数据永不注入 system prompt，保持 provider 前缀缓存稳定。

## 与现有机制的关系

- **TaskFlow** 负责同一 flow 内的步骤 DAG、重试、finish 与验证门；看板任务是其外层的跨会话队列。
- **现有协调工具**保持独立：`share_finding` / `peers_findings`（项目级 FAIL/FACT/PATCH 发现）和 `claim_scope`（advisory 路径声明）行为不变；board comment 是卡作用域的持久 handoff，不与 `.sherry/coordination.db` 同步。
- **产物存储**（`pub_base/artifact_store.py`）是按会话隔离的媒体存储；看板附件是任务级文件交接，绝不混用 `sherry-artifact://`。
- **共享工作区**复用 `writable_dirs`、`file_write_lock` 与两层 CAS，不新增目录锁。
- **项目级发现共享**以 `share_finding` / `peers_findings`（启用时）作为唯一通道；board comment 仅用于卡范围内 handoff，root 卡不再作为独立发现看板。

## 配置与源码

- 配置：[`config/features/agent_side/board.py`](../../config/features/agent_side/board.py)（`BOARD["claim_ttl_seconds"]`）。
- 队列核心：[`agent/tools/board/`](../../agent/tools/board/)、[`agent/tools/taskflow/clip.py`](../../agent/tools/taskflow/clip.py)。
- 测试：[`tests/agent/tools/board/`](../../tests/agent/tools/board/)。
