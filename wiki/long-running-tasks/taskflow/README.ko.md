# TaskFlow — DAG 의존성을 갖춘 영속적 다중 단계 태스크 플로우



[English](README.md) · [中文](README.zh.md) · **한국어** · [日本語](README.ja.md)



> TaskFlow는 SQLite(낙관적 락, WAL 모드) 기반의 턴 간 영속 태스크 플로우 관리 시스템입니다. 핵심 기능: 분리된 서브에이전트 단계 디스패치, DAG 기반 의존성 관리, 배치 병렬 디스패치, 전체 flow 유계 대기, 멱등 결과 주입. 세 개의 그룹화 도구가 16개 action의 완전한 라이프사이클 API를 구성하며 openclaw managedFlows 인터페이스와 대응됩니다: `taskflow(action="create")` → `taskflow(action="run_task")` → `taskflow(action="dispatch")` / `taskflow(action="wait_all")` → `taskflow(action="resume")` → `taskflow(action="finish")` / `taskflow(action="fail")` / `taskflow(action="cancel")`, 그리고 `taskflow_inspect(action="summary")`(읽기 전용 재조회), `taskflow(action="set_waiting")`(대기 상태 전환), `taskflow_inspect(action="progress")`(진행 보고서), `taskflow(action="budget")`(토큰/비용 예산), `taskflow(action="update_steps")`(단계 목록 전체 교체), `taskflow_inspect(action="list")`(세션 보드).



신뢰할 수 있는 소스: `agent/tools/taskflow/tools/*.py`, `agent/tools/taskflow/registry/store_sqlite.py`, `agent/tools/taskflow/config.py`. 도구 schema가 실무 참조입니다. `taskflow` 스킬은 2026-12-02에 은퇴했습니다.



---



## 목차



- [개요](#개요)

- [아키텍처](#아키텍처)

- [상태 머신](#상태-머신)

- [도구 패밀리 (3개 도구)](#도구-패밀리-3개-도구)

- [낙관적 락과 충돌 재시도](#낙관적-락과-충돌-재시도)

- [DAG 의존성 시스템](#dag-의존성-시스템)

- [병렬 단계 실행](#병렬-단계-실행)

- [멱등 리줌](#멱등-리줌)

- [이미 생성된 자식 에이전트를 동반한 충돌 재시도](#이미-생성된-자식-에이전트를-동반한-충돌-재시도)

- [플로우 계보](#플로우-계보)

- [영속화와 연결 라이프사이클](#영속화와-연결-라이프사이클)

- [알려진 제한 사항](#알려진-제한-사항)



---



## 개요



TaskFlow(`agent/tools/taskflow/`)는 SQLite(WAL 모드) 기반의 영속적 태스크 플로우 시스템으로, 여러 대화 턴에 걸친 다단계 작업을 관리합니다. 각 플로우는 라이프사이클(running → waiting → done/failed/cancelled)을 가지며, 단계는 서로 의존성을 선언할 수 있고, 결과는 분리된 자식 에이전트 세션에서 주입됩니다.



핵심 설계 결정:



- **낙관적 락**: 모든 변경이 `expected_revision`을 1씩 증분. 리비전 충돌로 동시 쓰기를 감지(최종 쓰기 우선이 아님).

- **state_json 내의 DAG**: 단계 의존성(`depends_on`), 상태, 결과는 모두 플로우의 `state_json` 컬럼 내에 저장——DAG 기능에 DB 스키마 마이그레이션 불필요.

- **분리된 디스패치**: 단계는 기존 spawn 파이프라인을 통해 분리된 자식 에이전트 세션을 spawn하여 실행. 결과는 announce/settle-wake 파이프라인을 통해 환류.

- **멱등 리줌**: `(flow_id, step_id, child_session_key, result, step_outcome)` 튜플을 지문화. 중복 배달은 두 번 주입되지 않음(체인 단계는 같은 자식 세션을 공유).

- **에러 즉 텍스트 계약**: 도구는 LLM에 비즈니스 에러를 발생시키지 않음. `Error:` 접두사의 사람 가독 문자열을 반환.



---



## 아키텍처



```

agent/tools/taskflow/

├── __init__.py              # 패키지 내보내기 (빌더 + 11개 모듈 함수)

├── config.py                # TaskFlowStatus, StepStatus 열거형, TERMINAL_STATUSES, TABLE_NAME

├── self_eval.py             # 옵트인 1–10 점수 자기 평가(완료 판정기 아님)

├── evidence_collector.py    # 결정적 handoff 사실 확인 + evidence 요약

├── registry/

│   ├── __init__.py

│   └── store_sqlite.py      # SQLite 영속화: create/get/update, WAL, busy_timeout,

│                            #   FlowConflictError/FlowNotFoundError/FlowExistsError,

│                            #   동기 경로 (get_flow_sync)

└── tools/

    ├── __init__.py           # build_taskflow_tools() → 3개 도구, scope=main_only

    ├── _dispatch.py          # monkeypatch 가능한 디스패치 시임 (spawn_subagent_direct)

    ├── _shared.py            # DAG 헬퍼 + 충돌 재시도 영속화

    ├── taskflow_merged.py    # 모델 면 디스패처: taskflow / taskflow_inspect

    ├── taskflow_create.py    # 플로우 생성, 초기 리비전 1

    ├── taskflow_run_task.py  # 단계 등록 + 디스패치 (또는 의존성 미충족 시 차단)

    ├── taskflow_dispatch.py  # 여러 준비 완료 단계를 배치 디스패치

    ├── taskflow_wait_all.py  # 전체 flow 유계 대기(자동 디스패치 wave + 재시도)

    ├── taskflow_resume.py    # 결과 주입, 완료 마크, 후속 단계 언락 (멱등)

    ├── taskflow_set_waiting.py # 플로우를 waiting 상태로 전환

    ├── taskflow_summary.py   # 읽기 전용 재조회 (충돌 후 재조회에도 사용)

    ├── taskflow_progress.py  # 읽기 전용 진행 보고서

    ├── taskflow_budget.py    # 토큰/비용 예산 조회와 설정

    ├── taskflow_update_steps.py # 단계 목록 전체 교체

    ├── taskflow_list.py      # 세션 단위 플로우 보드

    ├── taskflow_finish.py    # 완료 마크 (종단 상태)

    ├── taskflow_fail.py      # 실패 마크 (종단 상태)

    └── taskflow_cancel.py    # 플로우 취소 (종단 상태)

```



### 등록



도구는 `agent/tools/taskflow/tools/__init__.py`의 `build_taskflow_tools()`를 통해 등록되며, 세 개의 그룹화 도구를 `metadata = {"scope": "main_only"}` 및 `handle_tool_error = True` 태그와 함께 반환합니다. 서브에이전트 도구 정책은 이를 무조건 폐기——메인 에이전트만 공유 플로우 상태를 관리합니다.



---



## 상태 머신



### 플로우 상태 (`TaskFlowStatus`)



```

running ──→ waiting ──→ running (taskflow(action="resume") 경유)

  │                       └──→ done    (taskflow(action="finish"), 종단)

  │                       └──→ failed  (taskflow(action="fail"), 종단)

  │                       └──→ cancelled(taskflow(action="cancel"), 종단)

  └──→ done / failed / cancelled (running에서 직접)

```



종단 상태(`done`, `failed`, `cancelled`)는 불변: 모든 변경 도구는 상태 변경 전 `is_terminal(status)`을 점검하고 `Error: TaskFlow '<id>' is terminal (status=...); no further mutations allowed`를 반환합니다.



### 단계 상태 (`StepStatus`)



```

blocked → ready → dispatched → done

```



| 상태          | 의미                                                                             | 전환 트리거                                                     |

| ------------- | -------------------------------------------------------------------------------- | --------------------------------------------------------------- |

| `blocked`     | 의존성이 아직 모두 `done`이 아님; `taskflow(action="run_task")`는 등록만, spawn 없음       | `taskflow(action="resume")`이 의존성 충족 시 언락                         |

| `ready`       | 의존성 충족, 디스패치 대기                                                       | `taskflow(action="dispatch")`가 디스패치                                  |

| `dispatched`  | 분리된 자식 세션이 spawn됨, `child_session_key` 영속화됨                         | `taskflow(action="resume")`이 결과 주입                                    |

| `done`        | 결과가 `taskflow(action="resume")`로 주입되었고 **설정된 품질 게이트를 모두 통과**         | (이 단계의 종단 상태)                                           |

| `failed`      | 확정적 실패: 호출자가 `step_outcome="failure"`를 선언했거나 `response_schema` 결과가 재시도 예산을 다 쓰고도 부적합 | (이 단계의 종단 상태. 의존 단계는 `blocked` 유지)               |

| `skipped`     | `step_outcome="skipped"` 선언, 또는 의존성이 스킵/취소됨 (스킵은 하위로 전파)    | (이 단계의 종단 상태)                                           |

| `cancelled`   | 단계가 끝나기 전에 `taskflow(action="cancel")`이 플로우를 취소                             | (이 단계의 종단 상태)                                           |



> `done`은 "결과가 주입되었고 그 단계에 설정된 품질 게이트를 모두 통과했다"는 뜻입니다. **기대가 아무것도 설정되지 않은** 경우(`response_schema`, `judge_criteria`/`validation_criteria`, `retry_policy`)에는 예전 의미인 "결과가 주입됨"으로 퇴화하므로, 호출자가 `step_outcome="failure"`를 선언하지 않으면 실패한 자식도 `done`이 될 수 있습니다. 각 게이트가 무엇을 하는지 포함한 전체 규칙은 [판정 게이트](../gates/README.ko.md)에 있습니다.

> CompletionJudge 예산 소진(자식의 goal loop가 `goal_max_turns`를 다 써도 `DONE`이 아닌 경우)은 `step_outcome="blocked"`로 보고되며, `failure`도 `OK`도 아닙니다. 자식이 실제로 작업했으므로 단계는 부분 결과를 읽을 수 있는 상태로 유지되고, 의존 단계는 `blocked`로 남아 에이전트가 재시도·재계획·취소를 선택할 수 있습니다. `failed`는 확정적 실패나 복구 불가능한 schema 불일치에만 사용됩니다.

>

> `failed`·`skipped`·`cancelled`는 모두 의존 단계를 언락하지 않습니다. `failed` 의존성은 의존 단계를 `blocked`로 남기고(실패를 조용히 건너뛰면 안 됩니다), `skipped`/`cancelled` 의존성은 `skipped`를 의존 단계로 전파해 죽은 가지가 그 자리에서 정리되게 합니다.



### 기대 → 실제 폐루프



단계가 **기대**를 가질 수 있고 resume 경로가 **실제**를 짝지어 기록하므로, "이 단계가 요구한 일을 했는가"를 플로우 상태만으로 답할 수 있습니다.



기대 필드 (모두 선택 사항, `taskflow(action="run_task")`가 기록해 단계에 저장):



| 필드                  | 의미                                                                                     |

| --------------------- | ---------------------------------------------------------------------------------------- |

| `response_schema`     | 구조화 결과가 만족해야 하는 JSON Schema (Tier 1). spawn 계층의 `output_schema`로 자식의 출력 계약이 되기도 합니다. |

| `judge_criteria`      | LLM 단계 판정기에 넘길 자연어 합격 기준 (Tier 2). `judge_model`로 판정기 모델을 덮어쓸 수 있습니다. |

| `expected_params`     | 그 단계가 다루어야 할 구조화 입력 (기록만 하고 강제하지 않습니다).                        |

| `input_bindings`      | `{"param": "step-A.structured_result.files"}` — 상위 구조화 결과를 `## Input parameters` 블록으로 이 단계의 태스크 본문에 덧붙입니다. |

| `validation_criteria` | 기존 텍스트 기준. 있으면 판정됩니다 (`judge_criteria`가 없을 때 사용).                   |

| `retry_policy`        | 기존 실패 재시도 정책 (`max_retries`, `retry_delay_seconds`, `retry_on`).                |

| `file_deps`           | 이 단계의 검증이 의존하는 프로젝트 상대 소스 파일. 다른 단계가 그중 하나를 쓰면 finish 시 재검증에서 이 단계가 우선됩니다. |



실제 필드 (`taskflow(action="resume")`이 결과 항목에 기록):



| 필드                | 의미                                                                          |

| ------------------- | ----------------------------------------------------------------------------- |

| `step_id`           | 짝 키: 이 결과가 어느 단계의 것인지.                                          |

| `structured_result` | 파싱된 구조화 값 (호출자의 `structured_result` 또는 `result`에서).            |

| `schema_validated`  | `true` / `false` / `null` (schema 미설정) — Tier 1 판정 결과.                 |

| `step_outcome`      | 호출자가 선언했을 때 기록 (`success` / `failure` / `partial` / `skipped` / `blocked`).    |



두 품질 게이트는 이 순서로 연결되며 둘 다 단계 단위 선택 사항입니다 (정확한 실행 순서는 아래 `taskflow(action="resume")` 참조).



### 기존 단계 호환성



`status` 필드가 없는 단계는 `step_status()`로 처리: `child_session_key`를 가진 단계는 `dispatched`, 그렇지 않으면 `ready`로 취급. 해당 필드가 없는 플로우와의 하위 호환성을 보장합니다.



---



## 도구 패밀리 (3개 도구)



### taskflow(action="create")



```python

async def taskflow(action="create", flow_id: str, description: str = "", initial_state: dict | None = None,
                         deadline_hours: float | None = None, resumed_from: str | None = None) -> str

```



영속적 플로우를 `INITIAL_REVISION = 1`, 상태 `running`으로 생성. 플로우 id, 상태, 리비전을 반환. 같은 id의 비종단 플로우는 멱등 성공(`TaskFlow already exists ...`)을 반환합니다. 종단 플로우는 새 id 또는 `resumed_from`을 요구하는 에러를 반환합니다.



새 플로우가 이전 플로우를 **대체**할 때는 `resumed_from=<전임 flow_id>`를 전달합니다: 새 플로우는 `resumed_from`을 기록하고 전임자에는 `superseded_by`가 찍힙니다——[플로우 계보](#플로우-계보) 참조. 알 수 없는 전임자는 아무것도 생성하기 전에 거부되고, 자기 참조도 거부됩니다.



리소스 상한 (여기서 강제, 초과 시 `Error:` 텍스트): 플로우당 최대 `TASKFLOW_INFRA["max_steps_per_flow"]` (20)단계, 세션당 최대 `TASKFLOW_INFRA["max_flows_per_session"]` (20)개의 **활성** 플로우 — running/waiting만 해당하며 완료/취소된 플로우는 슬롯을 반환합니다(대체된 플로우도 마찬가지). `taskflow(action="plan")`은 플래너 호출을 소비하기 전에 동일한 플로우 수 상한을 적용합니다.



### taskflow(action="plan")

TaskFlow 플래너에게 의존성 순서의 단계 목록을 요청하고, 안정 id `plan-<sha256(session_id + goal)[:10]>`로 플로우를 생성해 todo 루트를 바인딩한 뒤 **모든 초기 ready 단계를 자동 dispatch**합니다(의존성 없는 형제). 수동 `taskflow(action="dispatch")`와 같은 배치 경로를 사용합니다. `depends_on`이 충족되지 않은 단계는 `blocked`로 남습니다. 개별 spawn 실패는 fail-open이며 해당 단계는 `ready`로 남습니다. 반환되는 plan은 dispatch 이후 상태와 자동 dispatch된 id를 보여줍니다. 계획된 step은 `auto: false`(기본 `true`)를 가질 수 있습니다: plan/resume/replan/update_steps는 자동 dispatch하지 않으며, 메인 에이전트가 상류 결과를 검토하고 `taskflow(action="dispatch", step_ids=[...])`를 명시적으로 호출할 때까지 `READY` 상태로 남고 `wait_all`과 완료 drain 힌트가 `Manual dispatch checkpoint`로 표시합니다. 플로우 생성 전에 플래너 prompt는 전체 원본 작업의 하드 제약(래퍼 꼬리 포함)을 받고, 파싱 후 전이적 `depends_on`을 약분한 뒤 그 제약, 독립 분기 간 겹치는 쓰기 경로, 단일 파일 과분할을 검증합니다 — 위반 시 한 번 수정 재시도 후에도 위반이면 플로우를 만들지 않고 실패합니다. dispatch되는 자식 작업에는 `## Hard constraints (authoritative)` 블록이 주입됩니다.



### taskflow(action="run_task")



```python

async def taskflow(action="run_task",
    flow_id: str, task: str, label: str | None = None,

    expected_revision: int | None = None,

    depends_on: list[str] | None = None,

    validation_criteria: str | None = None,

    retry_policy: dict | None = None,

    aggregate_deps: bool = False,

    response_schema: dict | None = None,

    expected_params: dict | None = None,

    input_bindings: dict | None = None,

    judge_criteria: str | None = None,

    judge_model: str | None = None,

    functional_role: str | None = None,

    step_model: str | None = None,

    step_timeout_seconds: float | None = None,

    priority: int | None = None,

    session_id: Annotated[str, InjectedState("session_id")] = "",

) -> str

```



플로우에 단계를 등록하고 분리된 자식 에이전트로 디스패치합니다. 단계 id는 `step-1`, `step-2` 순으로 자동 부여됩니다.



- **의존성 없음**(또는 충족) → 즉시 `dispatched`(자식 spawn).

- **의존성 미충족** → `blocked`로 등록하고 spawn하지 않습니다. 알 수 없는 의존성 id는 spawn이나 상태 변경 전에 거부됩니다.

- **기대 파라미터**는 단계에 저장되어 resume에서 적용됩니다: `response_schema`(spawn 계층에는 `output_schema`로 전달), `judge_criteria` / `judge_model`, `expected_params`, `input_bindings`.

- **실행 메타데이터**는 자식에게 전달됩니다: `functional_role`(researcher / executor / librarian / general), `step_model`, `step_timeout_seconds`. `priority`는 디스패치 순서 힌트입니다.

- 주지 않은 필드는 단계에 기록되지 않습니다. 이것이 "기대가 없는 플로우는 폐루프 도입 전과 바이트 단위로 동일"한 이유입니다.

- `step_id`, `child_session_key`, `revision`을 반환합니다(차단 시 `pending=[...]`로 미충족 의존성 목록).

### taskflow(action="dispatch")



```python

async def taskflow(action="dispatch",
    flow_id: str, step_ids: list[str],

    expected_revision: int | None = None,

    session_id: Annotated[str, InjectedState("session_id")] = "",

) -> str

```



하나 이상의 현재 준비 완료 단계를 배치 디스패치. 단계가 `ready` 상태이거나, `blocked`이지만 의존성이 충족된 경우(의존성이 **없는** 판단 차단 단계——판정이 멈춰 세웠거나 자식이 `budget_exhausted`로 끝난——포함) 디스패치 가능. 그 재디스패치가 지원되는 재시도 경로입니다(보통 `taskflow(action="update_steps")`로 작업을 고친 뒤).



- **전부 아니면 전무 검증**: 모든 id를 spawn 전에 검증. 알 수 없는 id, 이미 디스패치/완료된 단계, 의존성 미충족 차단 단계는 전체 호출을 거부, spawn 0건. 거부 메시지는 아직 `done`이 아닌 상류 단계 id를 명시합니다.

- **배치 중간 실패**: spawn이 배치 중간에 실패하면, 성공한 spawn을 1회 `update_flow`로 영속화하여 자식 에이전트를 누락하지 않음. 에러는 실패 및 디스패치된 단계 id를 명시.

- 플로우급 `child_session_key`는 의도적으로 수정하지 않음——단계별 child key가 권위 소스.



### taskflow(action="wait_all")



```python

async def taskflow(action="wait_all",
    flow_id: str,

    poll_interval_seconds: float = 0.5,

    session_id: Annotated[str, InjectedState("session_id")] = "",

) -> str

```



이 flow가 완료되거나 멈출 때까지 기다림: 디스패치된 단계가 남지 않거나(자동 디스패치되는 하류 wave와 재시도 대체를 추적), flow가 종단 상태가 되거나 타임아웃될 때까지. 이 플로우의 디스패치된 단계에 기록된 자식 세션만 폴링——무관한 백그라운드 자식 에이전트가 반환을 차단하지 않음.



- 알 수 없는/부재 중인 run은 완료된 것으로 간주(정지하지 않음).

- flow가 멈추면 보고서는 flow 상태, 상태별 카운트, 남은 비완료 단계별 상태와 블록/실패 사유, 다음 행동(finish / dispatch / resume / replan)을 담습니다.
- 타임아웃 시 부분 보고서를 반환하고 `wait_all`을 다시 호출하라고 안내합니다; 정착된 자식이 여전히 `dispatched`로 표시되면 `taskflow(action="resume")`을 호출할 수 있습니다.

- 디스패치된 단계가 하나도 없으면 즉시 상태별 카운트와 다음 행동(ready / 의존성 충족된 blocked 디스패치, 상류 자식 resume, 종료된 플로우면 finish)을 반환합니다——빈 한 줄 응답이 아닙니다.

- 통합 `taskflow` 도구는 액션 범위 `skip_heartbeat_actions=('wait_all',)`(구 `taskflow_wait_all`은 `skip_heartbeat=True`)를 가지므로 장시간 대기 시 stale 하트비트 kill이 발생하지 않습니다.

- 기본 데드라인은 설정된 최대 spawn 깊이로 DAG 임계 경로를 계산합니다: 각 노드는 `step_timeout_seconds`(또는 최대 깊이 서브트리 예산, 기본 5400초) + 30초 오버헤드를 기여하며, 직렬은 합산하고 병렬은 최대값을 사용합니다. 명시적 직접/내부 timeout은 깊이 1만으로 계산한 임계 경로 하한(미지정 단계당 기본 1800초)과 기본 최대 깊이 임계 경로 상한 사이로 클램프되어 기본보다 줄일 수 있지만 하한 아래나 상한 위로는 갈 수 없습니다. 모델용 `taskflow` schema는 `timeout_seconds`를 숨기고 버리므로 메인 에이전트는 대기를 줄일 수 없습니다.

- 레지스트리 시임(`get_run_by_child_session_key` / `is_live_unended_run`)은 지연 임포트되며 주입 가능하여 테스트 용이.



### taskflow(action="resume")



```python

async def taskflow(action="resume",
    flow_id: str, child_session_key: str = "", result: str = "",

    expected_revision: int | None = None, token_usage: dict | None = None,

    validation_criteria: str | None = None,

    structured_result: dict | None = None,

    step_outcome: str | None = None,

    auto_dispatch: bool = True,

) -> str

```



완료된 자식 세션 결과를 플로우 상태에 주입합니다(멱등). results에 `{child_session_key, result, result_hash, injected_at, step_id, schema_validated}`를 덧붙입니다(판명되면 `structured_result` / `step_outcome`도). 플로우가 `waiting`이면 `running`으로 되돌립니다.



**실행 순서** — 게이트는 서로 연결되며 모두 단계 단위 선택입니다: `retry_policy`(분류된 실패 또는 `schema_validated=false`가 **판정 호출 전에** 대체 자식으로 재디스패치) → `response_schema`(Tier 1, 무료 검증; 불일치는 `schema_error` 재시도) → `judge_criteria` / `validation_criteria`(Tier 2, 보조 LLM 판정기) → 호출자가 선언한 `step_outcome`(이 모두에 우선). 판정·예산·증거 인식 판정 프롬프트·페일오픈 규칙·`done`의 실제 의미는 [판정 게이트](../gates/README.ko.md)에 정리되어 있습니다.



**DAG 기록**: 게이트를 통과하면 해당 단계를 `done`으로 만들고 `unlock_dependents()`를 호출해 의존성이 충족된 `blocked` 단계를 `ready`로 옮깁니다. `failed` 단계는 의존 단계를 `blocked`로 남기고, `skipped`/`cancelled` 단계는 `skipped`를 의존 단계로 전파합니다. 언락된 단계 id를 반환합니다. 쓰기는 충돌 재시도 시 이미 확정된 판정을 새로 읽은 상태에 재적용하므로 두 자식이 동시에 완료해도 두 결과 모두 착지합니다([이미 생성된 자식 에이전트를 동반한 충돌 재시도](#이미-생성된-자식-에이전트를-동반한-충돌-재시도) 참조). `auto_dispatch=True`(기본)이면 ready 집합 전체가 즉시 유계 동시 배치로 spawn됩니다——[자동 디스패치 웨이브](#자동-디스패치-웨이브-taskflowactionresume) 참조. `auto_dispatch=False`면 언락만 하고 호출자가 `taskflow(action="dispatch")`로 명시적으로 처리합니다.

### taskflow(action="set_waiting")



```python

async def taskflow(action="set_waiting",
    flow_id: str, wait_reason: str = "",

    expected_revision: int | None = None,

) -> str

```



플로우를 `waiting` 상태로 전환하고 대기 사유를 기록. 대기 페이로드는 `taskflow(action="resume")`으로 클리어.



### taskflow_inspect(action="summary")



```python

async def taskflow_inspect(action="summary", flow_id: str) -> str
```



플로우 상태 전체를 읽기 전용으로 다시 읽습니다: status, revision, child_session_key, description, 모든 단계(status, depends_on, child_session_key와 설정된 기대 — `response_schema`의 properties/required, `judge_criteria`, `judge_model`, `input_bindings`, `expected_params`, 실행 메타데이터, 그리고 `block_reason` / `fail_reason` / `skip_reason`), 상태별 개수, results(각 항목의 `step_id`, `schema_validated`, `structured_result`, `step_outcome`, `judge_verdict` / `judge_reason`, 기록이 있으면 `token_usage`), wait 페이로드, summary, failure_reason, cancel_reason. 리비전 충돌 후의 지정 재읽기 단계이기도 합니다.

### taskflow_inspect(action="progress")



```python

async def taskflow_inspect(action="progress", flow_id: str) -> str
```



읽기 전용 완료 보고: 완료율, 전체 상태 분포(`done` / `dispatched` / `ready` / `blocked` / `failed` / `skipped` / `cancelled`), 착수할 만한 다음 단계, 그리고 **Needs a decision** 목록 — `failed` / `blocked` / `skipped` / `cancelled` 단계를 기록된 이유와 함께 열거합니다. `done` 단계가 둘 이상 `dispatched_at`을 가질 때는 남은 시간 추정도 냅니다. 플로우는 절대 변경하지 않습니다.

### taskflow(action="budget")



```python

async def taskflow(action="budget",
    flow_id: str, action: str = "query", token_budget: int | None = None,

    expected_revision: int | None = None,

) -> str

```



플로우의 토큰/비용 예산을 조회(`query`)하거나 설정(`set`)합니다. `query`는 `total_tokens`, `total_cost`, 예산, 남은 토큰, 상태(`ok` / 80%에서 `WARNING` / `EXCEEDED`)를 보고하고, `set`은 양의 `token_budget`을 요구하며 낙관적 락을 통해 기록합니다.



### taskflow(action="update_steps")



```python

async def taskflow(action="update_steps",
    flow_id: str, steps: list[dict],

    expected_revision: int | None = None,
    auto_dispatch: bool = True,

) -> str

```



플로우의 단계 목록을 전체 교체합니다(TaskFlow의 `todo`에 해당): 단계를 추가·삭제·재정렬하거나 `task`/`depends_on`을 다시 쓸 수 있습니다. 의존성이 충족된 ready 단계는 업데이트 후 자동 디스패치됩니다(`auto_dispatch=false` 또는 step `auto: false` 제외; `taskflow(action="dispatch")`는 실패 spawn 재시도나 보류/체크포인트 step dispatch에 사용). 안전 규칙은 `dispatched` 단계를 해당 `child_session_key`에 묶어 두고 `done` 단계 재작성을 거부합니다. 자식이 아직 실행 중인 `dispatched` 단계를 삭제하면 성공하지만 자식 키를 명시한 비차단 `Warning:`을 반환합니다.



### taskflow_inspect(action="list")



```python

async def taskflow_inspect(action="list", status_filter: str = "active") -> str
```



이 세션의 플로우에 대한 읽기 전용 보드: `"active"`(running + waiting), `"all"`(종단 상태 포함), 또는 정확한 상태 이름. 모든 읽기는 소유 `session_id`로 SQL 필터링되며, 렌더링된 표는 설명을 40자로 제한하고 flow 행의 `updated_at`을 읽습니다(값이 없는 구행은 기존 활동 스탬프로 폴백).



### taskflow(action="finish") / taskflow(action="fail") / taskflow(action="cancel")



```python

async def taskflow(action="finish", flow_id: str, summary: str = "", expected_revision: int | None = None) -> str

async def taskflow(action="fail", flow_id: str, reason: str = "", expected_revision: int | None = None) -> str
async def taskflow(action="cancel", flow_id: str, reason: str = "", expected_revision: int | None = None) -> str
```



종단 전환. `finish`는 `summary`, `fail`은 `failure_reason`, `cancel`은 `cancel_reason`을 기록합니다. 디스패치된 자식 세션은 계속 돌 수 있지만, 플로우가 종단 상태가 되면 `taskflow(action="resume")`은 모든 결과를 거부합니다. finish/fail/cancel 전에 주입해야 합니다.



`finish`는 DONE 전환을 여러 검사로 순서대로 지킵니다——**A** 모든 단계가 `done` 또는 `blocked`; **B** 미해결 단계를 남기지 않음(`failed`·`skipped`·`cancelled`·`blocked`는 id와 기록된 이유와 함께 보고); **C** `evidence_reconciliation`——Phase 1은 handoff/원장 모순과 `FAIL`/`[broken]`/`[stale]` 행을 결정적으로 거부하고, 원장 불가독 시 `evidence_unavailable`로 하드 거부합니다(비어 있고 읽을 수 있는 원장만 통과). Phase 2는 옵트인 목표 판정(구 Gate E를 흡수)으로 단계 수가 `EVIDENCE_RECONCILIATION["min_steps"]`(3) 이상일 때만 실행됩니다. 리플레이와 Phase 2는 페일오픈이지만 Phase 1 증거 읽기는 예외입니다. 거부 문구와 Phase 2 계약은 [판정 게이트](../gates/README.ko.md)에 정리되어 있습니다.







`cancel`은 종단화 전에 아직 끝나지 않은 모든 단계를 `cancelled`(취소 이유 포함)로 만듭니다. 플로우가 끝난 뒤에도 단계 상태가 `ready` / `dispatched` / `blocked`를 주장하지 않게 하기 위해서입니다.

---



## 낙관적 락과 충돌 재시도



모든 변경은 `UPDATE ... WHERE flow_id = ? AND expected_revision = ?`로 실행. 업데이트가 0행 매치되면, 쓰기가 충돌한(또는 플로우가 사라진) 것:



- **`FlowConflictError`**: 최신 리비전을 휴대하여 호출자가 재조회 후 재시도 가능. 에러 텍스트에 직접 사용 가능한 값이 내장: `expected_revision=2 but latest revision=3; re-read with taskflow_inspect(action="summary") and retry with expected_revision=3`.

- **`FlowNotFoundError`**: 플로우가 삭제됨.



**재시도 흐름** (LLM 관점):



1. `taskflow_inspect(action="summary", flow_id)`를 호출하여 재조회하고 최신 `revision` 획득.

2. `expected_revision=<최신 리비전>`으로 변경을 재적용.

3. 충돌 에러 텍스트에 직접 사용 가능한 재시도 값이 포함.



종단 플로우는 불변: 모든 변경 도구가 상태 변경 전 `is_terminal(status)`을 점검.



---



## DAG 의존성 시스템



DAG 필드는 완전히 `state_json` 내에 존재(DB 마이그레이션 불필요). `StepStatus` 열거형은 7개 상태(`blocked`, `ready`, `dispatched`, `done`, `failed`, `skipped`, `cancelled`)를 정의하고, `_shared.py`의 3개 순수 함수가 전환을 관리:



### deps_satisfied(step, steps) → bool



모든 `depends_on` id가 `steps`에 존재하고 `done`일 때 True. `depends_on`이 부재/빈은 자명하게 충족. 알 수 없는 dep id는 결코 충족되지 않음. **자기 의존성은 결코 충족되지 않아**, 자기 참조 단계를 안전하게 blocked 상태로 유지하며 무한 언락 루프를 발생시키지 않음.



### mark_step_done(steps, child_session_key) → str | None



`child_session_key`에 매칭되는 단계를 `done`으로 마크. 멱등: 동일 key에 대한 반복 호출은 동일 단계 id 반환. 해당 child key를 가진 단계가 없으면 `None` 반환.



### unlock_dependents(steps) → list[str]



`steps`를 **한 번만** 훑어 의존성이 충족된 `blocked` 단계를 `ready`로 옮기고 이번에 언락된 단계 id를 반환합니다. 단일 패스이므로 의존성 사이클이 무한 루프가 될 수 없습니다. 언락은 **실패를 인식**합니다: `failed`로 끝난(또는 아직 `blocked`/실행 중인) 의존성은 의존 단계를 `blocked`로 남기고, `skipped` 또는 `cancelled` 의존성은 `skip_reason`과 함께 `skipped`를 의존 단계로 전파합니다 — 죽은 가지가 그 자리에서 정리되고 플로우가 영원히 기다리지 않습니다.

---



### 합성 — `aggregate_deps`



`taskflow(action="run_task")`에 `aggregate_deps=true`를 넘기면 합성 단계가 의존성 단계의 기록된 결과를 디스패치되는 작업 텍스트 뒤에 받습니다. 집계는 `agent/tools/taskflow/tools/_shared.py::build_task_with_dep_results(step, steps, results)`가 구성합니다. `depends_on` 순서로 각 의존성 단계의 `child_session_key`를 flow의 `{child_session_key, result, result_hash}` 원장과 대조해 `## Upstream Results` 제목 아래에 덧붙입니다. 기록된 결과가 없는 의존성은 `no result recorded` 자리표시자가 됩니다.



플래그는 단계에 저장되므로 `taskflow(action="dispatch")`, CompletionJudge의 `failed` 재시도, 재시도 정책 경로가 저장된 `task`를 재작성하지 않고 집계를 다시 도출합니다. 기본값(`aggregate_deps` 없음 또는 false)은 디스패치 텍스트를 변경하지 않습니다.



## 병렬 단계 실행



두 도구가 독립 단계의 병렬 실행을 지원:



### 배치 디스패치 (`taskflow(action="dispatch")`)



모든 spawn 이전에 배치 전체를 검증(전부 아니면 전무). 이후 배치는 공유 `_dispatch.dispatch_child` 시임을 통해 **동시에** spawn하며, 동시 실행 수는 `TASKFLOW_INFRA["max_parallel_dispatch"]`(기본 4, 3-4개 분기 팬아웃에 맞춤: SUBAGENT 레인이 전역 배압이고, 이 상한은 동시에 몇 개의 spawn 호출이 비행 중인지만 결정)로 제한됩니다. 하나의 spawn 실패가 더 이상 형제 단계를 중단시키지 않습니다——성공한 자식은 모두 1회의 `update_flow`로 영속화되고, 실패한 단계 id는 모두 응답에 명시됩니다(`Error: dispatch failed for step_id(s) …; dispatched=[…]`). 실패한 단계에는 영속 마커 `last_spawn_error`(+ `last_spawn_failed_at`)가 붙습니다——하나라도 spawn했다면 같은 쓰기에, 전멸이면 마커 전용 쓰기에——성공한 dispatch는 둘 다 지우므로 board가 "재시도 대상"과 "다음 자동 wave가 시작할 작업"을 구분할 수 있습니다. `apply_dispatched_steps()` 헬퍼가 신규 조회된 단계 리스트에 기록된 디스패치 단계 페이로드를 재적용하며, `step_id`로 매칭——spawn된 자식 에이전트가 동시 쓰기로 인한 단계 리스트 재작성에 의해 유실되지 않음. `max_parallel_dispatch = 1`은 역사적인 순차 동작을 정확히 복원합니다.



### 자동 디스패치 웨이브 (`taskflow(action="resume")`)



resume은 언락한 의존 단계뿐 아니라 **ready 집합 전체**를 시작합니다(`auto_dispatch=True`, 기본값): `newly_ready ∪ all_ready` — 이번에 unlock한 하류와 이전부터 `ready`였지만 dispatch되지 않은 형제 — 를 같은 시임과 같은 `max_parallel_dispatch` 상한으로 동시에 spawn합니다. `auto_dispatch=False`면 기존의 "unlock만/새로 unlock된 집합만" 동작으로 돌아갑니다. spawn된 자식 키는 CAS 재시도 쓰기(`update_flow_with_conflict_retry`)로 영속화되므로 동시 쓰기가 그것들을 떨어뜨릴 수 없습니다. 각 단계의 디스패치 방식은 `taskflow(action="dispatch")`와 완전히 동일합니다(작업 바인딩 + 판정 피드백). 실패는 보고될 뿐 예외가 되지 않습니다: spawn하지 못한 단계는 `ready`로 남고 resume의 응답에 `auto_dispatch_failed=<step_id>: <error>`가 붙어 수동 재시도할 수 있으며, `last_spawn_error` 마커가 붙어 board가 계속 재시도 대상으로 표시합니다(나중에 성공하면 마커가 지워집니다). `auto: false` step은 wave에서 제외되어 `READY` 상태로 명시적 dispatch를 기다립니다. 이미 dispatched된 단계는 걸러지고 플로우 락 안에서 다시 확인되므로 넓은 스캔에서도 spawn은 정확히 한 번입니다.



### 전체 flow 유계 대기 (`taskflow(action="wait_all")`)



전체 flow 스코프: 이 flow의 디스패치된 단계에 기록된 자식 세션만 폴링하며, 자동 디스패치되는 하류 wave와 재시도 대체를 추적해 디스패치된 단계가 남지 않거나 flow가 종단 상태가 되거나 타임아웃될 때까지 기다림. 무관한 백그라운드 자식 에이전트로 인해 차단되지 않음. 폴링 간격에 하한 설정(최소 `0.05s`). 알 수 없는/부재 중인 run은 완료된 것으로 간주(정지하지 않음). 타임아웃 시 부분 보고서 반환.



---



### 실시간 진행



스텝은 **플로우별 플랫 목록**으로 보고됩니다. 각 행은 `step_id`, 작업 본문, 상태만 가지며 상태별 집계가 함께 제공됩니다(`agent/tools/taskflow/progress_push.py`). 스케줄러는 각 스텝 자체의 의존으로 해제하며 웨이브/라운드 투영이 없으므로, payload가 스텝 그룹 사이의 장벽을 암시하지 않습니다.



채팅 우측 상단의 진행 플로트(기본값은 알약 형태로 접힘)가 이 플랫 단계와 세션 할 일 목록을 함께 보여 줍니다. 두 부분 모두 WebSocket으로 도착합니다. 태스크플로 변경마다 `taskflow_updated`를 push하며, 그 페이로드는 `taskflow_refresh` 응답과 동일하므로 재연결 후 한 프레임으로 복원됩니다. 폴링은 없습니다.



## 멱등 리줌



`taskflow(action="resume")`은 `(flow_id, step_id, child_session_key, result, step_outcome)` 튜플을 SHA-256으로 16 헥스 문자로 잘라 지문화. 주입 전에 플로우의 `results` 리스트에 동일한 `result_hash`가 이미 존재하는지 확인. 존재하는 경우, 호출은 no-op: 재주입도 리비전 증분도 수행하지 않음. 이를 통해 announce 파이프라인의 중복 배달이 안전해짐——중복 배달이 상태를 손상시키지 않음.



---



## 이미 생성된 자식 에이전트를 동반한 충돌 재시도



자식 세션이 이미 spawn되었지만 낙관적 락 쓰기가 경합에 패배한 경우, 자식 에이전트는 결코 조용히 폐기되지 않음. `_shared.py`의 `update_flow_with_conflict_retry()`가 이를 처리:



1. spawn 성공 후, 호출자가 `build_state` 콜백으로 이 함수를 호출.

2. `FlowConflictError` 시: 플로우를 재조회하고, 최신 데이터에 대해 `build_state(fresh_flow, attempt)`를 재호출하여 최대 `PERSIST_MAX_ATTEMPTS = 3`회까지 재시도.

3. `FlowNotFoundError` 또는 종단 상태의 신규 플로우 시: spawn된 모든 `child_session_key`를 명시한 에러 반환——호출자는 key로 회복해야 하며, 재디스패치하지 않아야 함.

4. 재시도 횟수 소진 시: 동일하게 모든 child key를 명시한 에러 반환.



`build_state` 콜백은 신규 플로우와 시도 횟수를 수신하여, 최신 데이터에 대해 상태를 재구성 가능(예: 현재 단계 수에 기반하여 `step_id` 재할당).



---



## 플로우 계보



`task_flows`의 NULL 허용 컬럼 두 개가 플로우의 진화를 기록합니다(`resumed_from TEXT`, `superseded_by TEXT`. 현재 스키마에 있으며 계보가 없는 행은 NULL로 읽힙니다):



| 컬럼 | 기록 시점 | 의미 |

| ---- | --------- | ---- |

| `resumed_from` | 플로우 생성 시(`taskflow(action="create", resumed_from=…)`) | 이 플로우가 이어받는 전임 flow_id |

| `superseded_by` | 후속 생성 시, 전임자에 각인 | 이 플로우를 대체한 후속 flow_id |



기록 지점은 **생성** 경로이며 `taskflow(action="replan")`이 아닙니다: replan은 플로우의 남은 단계를 **제자리에서** 재생성하고(동일 `flow_id`에 `update_flow_with_conflict_retry` 실행) 새 플로우를 분기하지 않으므로 기록할 계보가 없습니다. `taskflow(action="finish")`는 두 컬럼 모두 건드리지 않습니다——완료는 종단 상태이지 대체가 아닙니다.



귀결: `get_active_flows_sync`는 대체된 플로우를 제외합니다(상태가 여전히 `running`/`waiting`이어도——계속 엔포서, 진행 패널, 세션별 플로우 수 상한이 모두 이 읽기 지점을 통과합니다). 반면 `get_all_flows_sync(session_id, "all")`은 역포인터와 함께 여전히 표시합니다——이력 뷰는 그것을 유지합니다. `taskflow_inspect(action="summary")`는 두 포인터를 렌더링합니다(`resumed_from: …`, `superseded_by: …`). 역포인터 쓰기는 일반 세션 스코프 UPDATE이며 `expected_revision`을 **의도적으로 올리지 않습니다**: 계보는 메타데이터이고, 전임자의 리비전을 보유한 호출자를 무효화해서는 안 되기 때문입니다.



---



## 영속화와 연결 라이프사이클



`store_sqlite.py`는 서브에이전트 레지스트리의 청사진을 추종:



- **데이터베이스**: `src/data/registry.db` (`task_flows` table)

- **테이블**: `task_flows(flow_id TEXT PK, state_json TEXT NOT NULL, wait_json TEXT, expected_revision INTEGER NOT NULL, status TEXT NOT NULL, child_session_key TEXT)`

- **WAL 모드**: 프로세스 단위로 `_switch_to_wal_if_needed()`를 통해 1회 전환. 파일이 이미 WAL인 경우 pragma를 스킵.

- **비지 타임아웃**: 모든 연결에서 `5000ms` (첫 번째 구문). journal-mode 전환은 이를 확실히 존중하지 않으므로, try/except로 개별 허용.

- **비동기 초기화**: 프로세스 단위 1회, 호출자 이벤트 루프가 소유하는 `asyncio.Lock` 하에서 실행. 타 루프는 `_initialized`를 폴링(타 루프의 락에 절대 접근하지 않음——스레드 안전하지 않은 `call_soon` 웨이크업 회피).

- **동기 경로**: `get_flow_sync()`는 표준 라이브러리 `sqlite3`를 사용하며, `threading.Lock`으로 보호된 1회성 테이블 생성. 실패 시 로그 출력 후 `None` 반환(이벤트 루프가 존재하지 않는 시스템 프롬프트 주입용).



---



## 알려진 제한 사항



- **`done` ≠ 성공**: 단계 `done`은 "결과가 주입되었고 **그 단계에 설정된 품질 게이트를 모두 통과했다**"는 뜻입니다. **기대가 아무것도 설정되지 않은** 경우(`response_schema`, `judge_criteria`/`validation_criteria`, `retry_policy`)에는 예전 의미로 퇴화하므로, 호출자가 `step_outcome="failure"`를 선언하지 않으면 실패한 자식이 `done`이 됩니다. 폐루프가 실패를 잡게 하려면 기대를 선언하거나(`response_schema` 검증은 판정기 호출 전에 무료로 실행됩니다) 결과를 선언하십시오. `failed`는 의존 단계를 막고, `retry_policy`는 예산이 남는 동안 종료된 자식을 재디스패치합니다(판정기는 `block` 판정이나 예산 소진 시 `blocked`를 붙입니다). 각 게이트가 무엇을 하는지 포함한 전체 규칙은 [판정 게이트](../gates/README.ko.md)에 있습니다.

- **`taskflow(action="wait_all")` 타임아웃은 전체 flow 유계 폴링**: 완료되지 않는 자식 세션이 자동으로 플로우를 실패시키지 않음. 타임아웃은 부분 보고서를 반환하며 다시 `wait_all`을 호출하면 대기를 계속함.

- **단계 id는 순차 할당**: 등록 시 `step-{len(steps)+1}` 할당. 단계가 동시에 추가되는 경우, id는 충돌 재시도 시 `build_state` 내에서 재계산.
