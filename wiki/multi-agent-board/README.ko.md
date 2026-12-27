# 영속 보드 큐와 카드 간 정보 공유

[English](README.md) · [中文](README.zh.md) · **한국어** · [日本語](README.ja.md)

보드 계층은 Sherry의 기존 TaskFlow, Subagent 레지스트리, lane 시스템, 협조 도구 위에 세션 간 영속 작업 큐를 추가합니다. **카드**는 `kanban_tasks`의 한 행이며, board worker는 일반적인 `spawn_subagent_direct` 경로로 그 카드를 실행합니다.

## 개요

| 구성 요소 | 용도 | 저장소 / 진입점 |
| --- | --- | --- |
| 보드 작업 큐 | 세션 간 수동 생성 및 의존성이 있는 카드 | `registry.db`의 `kanban_tasks` / `kanban_dependencies` |
| 보드 이벤트 | 댓글, 첨부, 수명주기 감사 | `kanban_events` |
| Board Dispatcher | 원자 claim + 기존 spawn 재사용 | `agent/tools/board/dispatcher.py` |
| 작업 첨부 | 카드 간 산출물 경로 전달 | `task_attachments` + `board_attachments/` |
| Worker 컨텍스트 | 경계가 있는 부모/댓글/첨부 인계 | `agent/tools/board/context.py` |

열 상태는 `queued`, `running`, `blocked`, `done`, `cancelled`입니다(`ready`는 상태에서 파생되며 저장하지 않음). `running`은 커널만 쓸 수 있고, 사용자는 blocked 카드를 다시 큐에 넣거나 queued/blocked 카드를 취소할 수 있습니다.

## 큐, 범위, Dispatcher

- 모든 store/도구/HTTP 호출은 `board_id`가 필수이며, worker는 `SubagentRunRecord.board_id` / `board_task_id`로 자신의 보드에 바인딩되고 보드 간 접근은 거부됩니다.
- `dispatch_once`는 준비된 카드를 하나의 원자적 SQLite `UPDATE`로 claim한 뒤 `functional_role`, 선택적 `expert_id`, `board_id`, `board_task_id`를 전달해 `spawn_subagent_direct`를 호출합니다. 작업 텍스트에는 `compose_board_task_prompt`로 컨텍스트를 앞에 붙입니다.
- 동시성과 호스트 부하는 기존 `LaneManager`와 load gate에 맡기며, 메모리 압력 게이트, worker 하트비트, PID 지문, 새 재시도 루프는 추가하지 않습니다.
- 기존 subagent sweeper(`agent/tools/subagent/registry/sweeper.py::_do_sweep`)가 `process_board_queue`를 호출해 실행 중 카드를 `subagent_runs` / `task_flows`와 대조하고 준비된 queued 카드를 디스패치합니다.
- 카드가 `done`이 되면 대조 로직이 경계가 있는 `result` / `handoff` 스냅샷을 `kanban_tasks.metadata`에 기록합니다. 실패한 run은 카드를 `blocked`로 바꿔 수동 재큐를 기다립니다. 만료된 미-spawn claim은 live run을 건드리지 않고 회수됩니다.

## 카드 간 컨텍스트 공유

`build_board_worker_context`는 다음 네 구간을 순서대로 생성합니다.

1. `## Board Task` — board id, task id, 제목；
2. `## Attachments` — 이 카드의 영속 첨부 경로；
3. `## Parent task results` — `done`인 직접 의존성만, 공유 water-filling 클립(의존성당 4 KB, 합계 16 KB) 사용；
4. `## Comments` — 이 카드의 최신 댓글(20개, 각 1 KB, 합계 8 KB)과 짧은 `## Board Coordination` 안내.

`flow_id`가 있는 카드는 TaskFlow의 `## Upstream Results` / `## Input parameters`를 중복 주입하지 않습니다. flow 내부 인계는 계속 TaskFlow가 담당합니다.

## 도구와 HTTP

| 영역 | 작업 |
| --- | --- |
| 도구 | `board_create`, `board_list`, `board_move`, `board_dispatch`, `board_show`, `board_comment`, `board_attach` |
| HTTP | `GET/POST /board/tasks`, `GET/PATCH /board/tasks/:task_id`, `POST /board/tasks/:task_id/dispatch`, `POST /board/tasks/:task_id/comments` |
| 첨부 | `board_attach`는 `<registry-db-dir>/board_attachments/<board_id>/<task_id>/`로 복사하고(파일당 25 MB, 호출당 20개) `metadata["artifacts"]`를 갱신합니다 |

`board_comment`는 `kanban_events`에 댓글만 쓰며 카드 상태를 바꾸지 않습니다. `board_show`는 읽기 전용으로 같은 보드의 카드 상세, 댓글, 부모 요약, 첨부 경로를 돌려줍니다. 댓글과 카드 데이터는 system prompt에 주입되지 않아 provider 접두사 캐시가 안정적으로 유지됩니다.

## 기존 메커니즘과의 관계

- **TaskFlow**는 같은 flow 내 DAG, 재시도, finish, 검증 게이트를 담당합니다. 보드 카드는 그 바깥의 세션 간 큐입니다.
- **기존 협조 도구**는 분리된 채로 유지됩니다. `share_finding` / `peers_findings`(프로젝트 단위 FAIL/FACT/PATCH 메모)와 `claim_scope`(advisory 경로 주장)는 변경하지 않으며, board comment는 카드 단위 영속 handoff이고 `.sherry/coordination.db`와 동기화하지 않습니다.
- **산출물 저장소**(`pub_base/artifact_store.py`)는 세션별 미디어 저장소이며, 보드 첨부는 작업 단위 파일 전달이라 `sherry-artifact://`와 섞이지 않습니다.
- **공유 작업공간**은 `writable_dirs`, `file_write_lock`, 이중 CAS를 재사용하고 새 디렉토리 잠금을 추가하지 않습니다.
- **프로젝트 수준 findings**는 (활성화 시) `share_finding` / `peers_findings`를 단일 채널로 사용하고, board comment는 카드 범위 handoff에만 사용합니다. root 카드를 별도 findings 게시판으로 쓰지 않습니다.

## 설정과 소스

- 설정: [`config/features/agent_side/board.py`](../../config/features/agent_side/board.py) (`BOARD["claim_ttl_seconds"]`).
- 큐 코어: [`agent/tools/board/`](../../agent/tools/board/), [`agent/tools/taskflow/clip.py`](../../agent/tools/taskflow/clip.py).
- 테스트: [`tests/agent/tools/board/`](../../tests/agent/tools/board/).
