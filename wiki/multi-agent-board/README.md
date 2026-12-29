# Persistent Board Queue and Cross-Card Sharing

**English** · [中文](README.zh.md) · [한국어](README.ko.md) · [日本語](README.ja.md)

The board layer adds a persistent, cross-session task queue on top of Sherry's existing TaskFlow, Subagent registry, lane system and coordination tools. A **card** is one `kanban_tasks` row; a board worker executes that card through the normal `spawn_subagent_direct` path.

## Overview

| Component | Purpose | Storage / entry point |
| --- | --- | --- |
| Board task queue | Cross-session, human-created cards with dependencies | `kanban_tasks` / `kanban_dependencies` in `registry.db` |
| Board events | Comments, attachments, lifecycle audit | `kanban_events` |
| Board Dispatcher | Atomic claim + existing spawn | `agent/tools/board/dispatcher.py` |
| Task attachments | Cross-card artifact path handoff | `task_attachments` + `board_attachments/` |
| Worker context | Bounded parent/comment/attachment handoff | `agent/tools/board/context.py` |

Columns are `queued`, `running`, `blocked`, `done`, and `cancelled` (`ready` is derived, not stored). `running` is kernel-only; users may requeue a blocked card or cancel a queued/blocked card.

## Queue, Scope and Dispatcher

- Every store/tool/HTTP call requires a `board_id`; workers are bound to their board through `SubagentRunRecord.board_id` / `board_task_id`, and cross-board access is rejected.
- `dispatch_once` claims ready cards with one atomic SQLite `UPDATE`, then calls `spawn_subagent_direct` with `functional_role`, optional `expert_id`, `board_id`, and `board_task_id`; the prompt is prefixed with `compose_board_task_prompt`.
- Concurrency and host load stay with the existing `LaneManager` and load gate. No new memory-pressure gate, worker heartbeat, PID fingerprint, or retry loop is added.
- `process_board_queue` is called from the existing subagent sweeper (`agent/tools/subagent/registry/sweeper.py::_do_sweep`): it reconciles running cards with `subagent_runs` / `task_flows` and dispatches ready queued cards.
- When a card reaches `done`, the reconciler stores a bounded `result` / `handoff` snapshot in `kanban_tasks.metadata`; failed runs mark the card `blocked` for manual requeue. Expired un-spawned claims are reclaimed without touching live runs.

## Cross-Card Context Sharing

`build_board_worker_context` produces four bounded sections in order:

1. `## Board Task` — board id, task id, title;
2. `## Attachments` — this card's persisted attachment paths;
3. `## Parent task results` — only direct dependencies in `done` state, clipped with the shared water-filling helper (4 KB per dependency, 16 KB total);
4. `## Comments` — the latest comments on this card (20 items, 1 KB each, 8 KB total), followed by short `## Board Coordination` instructions.

Flow-linked cards do not repeat TaskFlow's `## Upstream Results` or `## Input parameters`; those remain owned by TaskFlow.

## Tools and HTTP

| Surface | Operations |
| --- | --- |
| Tools | `board_create`, `board_list`, `board_move`, `board_dispatch`, `board_show`, `board_comment`, `board_attach` |
| HTTP | `GET/POST /board/tasks`, `GET/PATCH /board/tasks/:task_id`, `POST /board/tasks/:task_id/dispatch`, `POST /board/tasks/:task_id/comments` |
| Attachments | `board_attach` copies files into `<registry-db-dir>/board_attachments/<board_id>/<task_id>/` (25 MB/file, 20 files/call) and updates `metadata["artifacts"]` |

`board_comment` writes only a `kanban_events` comment; it never changes card state. `board_show` is read-only and returns same-board details, comments, parent summaries, and attachment paths. Comments and card data are never injected into the system prompt, keeping the provider prefix cache stable.

## Relationship to Existing Mechanisms

- **TaskFlow** handles same-flow step DAGs, retries, finish and verification gates. Board tasks are the outer cross-session queue.
- **Existing coordination tools** stay separate: `share_finding` / `peers_findings` (project-level FAIL/FACT/PATCH notes) and `claim_scope` (advisory path claims) are unchanged; board comments are card-scoped persistent handoffs and are not synchronized into `.sherry/coordination.db`.
- **Artifact store** (`pub_base/artifact_store.py`) is per-session media storage; board attachments are task-level file handoff and never mix with `sherry-artifact://`.
- **Shared workspaces** reuse `writable_dirs`, `file_write_lock` and two-layer CAS; no new directory lock is added.
- **Project-level findings** use `share_finding` / `peers_findings` (when enabled) as the single findings channel; board comments remain card-scoped handoff, and a root card is not a separate findings board.

## Configuration and Source

- Config: [`config/features/agent_side/board.py`](../../config/features/agent_side/board.py) (`BOARD["claim_ttl_seconds"]`).
- Queue core: [`agent/tools/board/`](../../agent/tools/board/), [`agent/tools/taskflow/clip.py`](../../agent/tools/taskflow/clip.py).
- Tests: [`tests/agent/tools/board/`](../../tests/agent/tools/board/).
