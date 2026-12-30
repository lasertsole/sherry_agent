# ⏳ 장시간 실행 작업: TaskFlow, 예산, 데드라인, 메모리, 연속성

[English](README.md) · [中文](README.zh.md) · **한국어** · [日本語](README.ja.md)

> **저장소(2026-11-13):** TaskFlow, todos, 서브에이전트 레지스트리, 증거 원장은 이제 `src/data/registry.db`(`task_flows` / `todos` / `subagent_runs` / `evidence_events` 테이블)를 공유합니다. 부팅 시 일회성 마이그레이션이 기존 저장소 DB를 복사하고 `*.bak`으로 이름을 바꿉니다.

> 에이전트가 단일 턴을 넘어 살아남는 작업을 어떻게 수행하는가: 영속 SQLite DAG 엔진(`taskflow` / `taskflow` / `taskflow_inspect`, 19개 action을 다루는 3개 그룹화 도구)이 의존 관계가 있는 단계를 대화 턴에 걸쳐 추적하고, 각 단계를 분리된 자식 서브에이전트로 디스패치하며, 옵트인 정책에 따라 실패/사망 단계를 자동 재디스패치하고, 수용 기준을 가진 단계 결과를 TaskFlow 결정 모델(`TASKFLOW_LLM_*`, 미설정 시 보조 LLM)이 심사하고(`pass` / `retry` / `block`), 예산 대비 토큰/비용 지출을 집계하고, 백그라운드 sweeper가 기한 초과 또는 유휴 flow를 만료시키며, 세션별로 격리된 flow 보드를 제공하고(모든 읽기가 SQL 계층에서 소유 세션을 필터링하며, 자식 에이전트는 taskflow/todolist/knowledge 도구를 받지 않습니다), 2계층 메모리 시스템, 요약↔TaskFlow 브리지, 도구 출력 한 줄 요약, 세션 간 연속성, 서브에이전트 완료 시 메모리 역류, 그리고 활성 flow를 시스템 프롬프트에 자동 재주입하는 것을 통해 컨텍스트를 앞으로 전달합니다.

사실상의 기준(source of truth): `agent/tools/taskflow/**`, `agent/tools/memory.py`, `agent/middlewares/summarization/core.py`(TaskFlow 컨텍스트 블록), `agent/middlewares/subagent_completion_drain/core.py`(메모리 역류), `agent/middlewares/task_intent/core.py`, `agent/middlewares/todo_continuation/core.py`, `context_engine/session_continuity.py`, `workspace/prompt_builder.py`, `pub/func/message/tool_output_prune.py`, `agent/tools/subagent/registry/sweeper.py`, `agent/wrapper/**`, `config/features/**`. 아래의 모든 상수, 시그니처, 줄 번호는 해당 코드와 대조하여 검증했습니다.

## 목차

- [개요](#-개요)
- [TaskFlow 엔진](engine/README.ko.md)
  - [TaskFlow DAG 엔진](engine/README.ko.md#-taskflow-dag-엔진)
  - [단계 재시도 정책](engine/README.ko.md#-단계-재시도-정책)
  - [토큰 / 비용 예산](engine/README.ko.md#-토큰--비용-예산)
  - [작업 데드라인](engine/README.ko.md#-작업-데드라인)
  - [결과 검증](engine/README.ko.md#-결과-검증)
  - [진행 보고서](engine/README.ko.md#-진행-보고서)
  - [유휴 감지](engine/README.ko.md#-유휴-감지)
  - [세션 보드와 격리](engine/README.ko.md#-세션-보드와-격리)
- [메모리와 연속성](memory/README.ko.md)
  - [계층형 메모리](memory/README.ko.md#-계층형-메모리)
  - [요약 ↔ TaskFlow 조정](memory/README.ko.md#-요약--taskflow-조정)
  - [서브에이전트 메모리 역류](memory/README.ko.md#-서브에이전트-메모리-역류)
  - [도구 출력 요약](memory/README.ko.md#-도구-출력-요약)
  - [세션 연속성](memory/README.ko.md#-세션-연속성)
  - [TaskFlow 자동 재개](memory/README.ko.md#-taskflow-자동-재개)
- [판정 게이트](gates/README.ko.md)
- [증거 원장](gates/evidence-ledger/README.ko.md)
- [동시성 레인](lanes/README.ko.md)
- [WorkMode 하위 메커니즘](workmode/README.ko.md)
- [미참조 플로 고아 GC](#-미참조-플로-고아-gc)
- [디스패치 직렬화와 멱등 플래닝](#-dispatch-serialization--idempotent-planning)
- [설정 레지스트리](#-설정-레지스트리)
- [아키텍처 다이어그램](#-아키텍처-다이어그램)
- [API 레퍼런스](#-api-레퍼런스)
- [테스트](#-테스트)
- [알려진 한계](#-알려진-한계)

## 🎯 개요

장시간 실행 작업 스택은 메인 에이전트가 멀티턴 작업을 **영속 flow**로 분해하고, 단계들이 서로 의존할 수 있게 하며, 준비된 각 단계를 자식 서브에이전트로 디스패치하고, 프로세스 재시작을 견디게 합니다. 여섯 개의 하위 시스템이 협력합니다:

| # | 하위 시스템 | 진입점 | 영속 위치 |
| :- | :--- | :--- | :--- |
| 1 | **TaskFlow DAG 엔진** | `agent/tools/taskflow/` | `src/data/registry.db`(SQLite, WAL) |
| 2 | **토큰 / 비용 예산** | `taskflow(action="budget")`, `taskflow(action="resume")` | `task_flows.total_tokens` / `total_cost` / `token_budget` |
| 3 | **데드라인** | `taskflow(action="create", deadline_hours=…)` + sweeper | `task_flows.deadline_ts` |
| 4 | **유휴 감지** | sweeper `_scan_stale_waiting_taskflows` | `wait_json`의 오래된 마커 |
| 5 | **연속성 / 자동 재개** | `context_engine/session_continuity.py`, `workspace/prompt_builder.py` | `src/data/session_continuity/*.json` + 프롬프트 블록 |
| 6 | **미참조 플로 고아 GC** | sweeper `_unreferenced_flow_sweep` / `_liveness_sweep` | `task_flows.updated_at` / 활성 `todos` |

전체를 관통하는 설계 계약은 **오류를 텍스트로 반환**하는 것입니다: 도구는 비즈니스 오류를 모델에 던지지 않고 `Error:`로 시작하는 사람이 읽을 수 있는 문자열을 반환합니다. 모든 백그라운드 훅은 **페일오픈(fail-open)**입니다 — 레지스트리를 쓸 수 없거나 sweeper가 죽어도 "장시간 작업 컨텍스트 없음"으로 퇴화할 뿐, 턴을 깨뜨리지 않습니다.

## ♻️ 미참조 플로 고아 GC

TaskFlow는 **활성 todo 루트**로 살아 있습니다. `taskflow(action="create")`와 `taskflow(action="plan")`은 생성 시 플로우 수준 `pending` todo를 한 행 바인딩하며(`step_id` 없음), 이 todo는 플로우가 터미널이 된 뒤에만 완료할 수 있습니다. `todo`는 이를 이어서 포함해야 합니다. 로컬 `patch`/`add`/`remove` action을 우선하세요(`todo_id`와 `flow_id`를 보존합니다). 전체 `replace`는 id를 다시 발급하므로 루트 todo가 고아가 될 수 있습니다. sweeper는 부팅 시와 매 tick마다 두 개의 보완 패스를 실행합니다:

| 패스 | 조건 | 동작 |
| :--- | :--- | :--- |
| 미참조 마크 | todo 상태가 `pending`/`in_progress`이고 `flow_id`가 있음 | 해당 플로우를 도달 가능으로 표시 |
| 미참조 스윕 | 비터미널·supersede되지 않음·활성 루트 없음, `updated_at`이 `unreferenced_flow_grace_seconds`(300초)보다 오래됨 | `failed` / `orphan_unreferenced` |
| 자식 세션 liveness | session key가 `agent:*:subagent:*` 또는 `agent:*:swarm:*`, 라이브 run 없음, 같은 grace 초과 | `failed` / `session_dead` |
| 플로우 liveness | 메인 세션이 `stale_action_hours`(12시간) 무활동, 라이브 자식 없음 | `failed` / `stale_swept` 또는 `session_dead` |
| 좀비 todo | 활성 todo가 failed/cancelled 플로우를 참조 | todo를 `cancelled` |
| prune | 터미널/superseded 행이 `max_total_flows_per_session`(200) 초과 | 가장 오래된 행 삭제 |

라이브 자식은 수집을 거부합니다. grace는 `todos`와 `task_flows` 테이블 사이의 생성/바인드 경쟁을 덮고, 세션 수준 liveness는 이미 만료된 플로우만 대상으로 하므로 socket이 없는 부팅에서 최근 작업을 대량으로 오살하지 않습니다. 모든 mutation은 `updated_at`을 갱신하고, 터미널 전이는 `terminal_reason`을 기록합니다. superseded 전임자는 `cancelled` / `superseded`가 됩니다. `taskflow(action="finish")`에는 세 개의 독립 예산(nudge, 연속 실패, 프로토콜 위반)이 있어 초과 시 자동 실패하고 detached 자식을 기록하며, `auto_kill_on_detach`가 켜져 있으면 **kill**합니다——실패한 flow는 결과를 받을 수 없으므로 살려 두면 레인만 차지합니다. `depends_on` 순환은 생성/갱신 시 거부되며(깊이 우선, id는 이미 검증됨) 비활성 스윕까지 flow를 붙잡지 않습니다. `supersede`는 `expected_revision`을 올리므로 이전 리비전을 가진 작성자는 취소된 flow를 되살리는 대신 CAS에 실패합니다. stale-WAITING 마커는 `updated_at`을 건드리지 않고 페이로드를 씁니다——그 컬럼이 바로 스윕이 읽는 비활성 시계입니다. `todo` 전체 교체는 하나의 트랜잭션이므로 루트 쿼리는 DELETE와 INSERT 사이의 빈 창을 보지 않습니다.

전체 교체가 루트 todo를 버리면 유예 기간을 기다리지 않고 `update_todos`가 고아 flow를 즉시 보상한다(정책: `TODOLIST_INFRA["orphan_flow_on_drop"]`). 곧바로 세션 범위 sweep이 실행되고, flow가 종료 상태가 되면 루트 todo에 즉시 알린다. 활성 flow와 비슷한 목표의 생성은 `ack_dup`이 없으면 경고한다.

출처: `agent/tools/taskflow/registry/store_sqlite.py`, `agent/tools/subagent/registry/sweeper.py`, `agent/tools/todolist/service.py`, `agent/tools/taskflow/tools/taskflow_create.py`, `agent/tools/taskflow/tools/taskflow_finish.py`, `agent/tools/taskflow/tools/_shared.py`, `config/features/agent_side/taskflow_infra.py`; 테스트: `tests/agent/tools/taskflow/test_unreferenced_flow_gc.py`, `tests/agent/tools/taskflow/test_reference_integrity.py`.

## 🔒 Dispatch Serialization & Idempotent Planning

- `taskflow(action="plan")`이 자동 생성하는 id가 이제 **안정적**입니다: `plan-<sha256(session_id + goal)[:10]>`. 같은 세션에서 같은 goal을 다시 계획하면 기존 **비터미널** 플로우를 멱등 성공으로 반환하고 두 번째 플로우를 만들지 않습니다. 터미널 플로우는 여전히 오류입니다(다른 id 또는 후속 플로우 사용). `flow_id`는 전역 기본 키이고 소유권은 세션 단위이므로 seed에 session id를 포함합니다. 생성 후 **모든 초기 ready step**을 자동 dispatch합니다(의존성 없는 형제들). 개별 spawn 실패는 fail-open(해당 step은 `ready` 유지)입니다. 출력되는 plan은 dispatch 이후 상태를 보여줍니다. `taskflow(action="replan")`과 `taskflow(action="update_steps")`도 새 ready step을 같은 방식으로 자동 디스패치합니다(`auto_dispatch=False`면 ready로 남습니다).
- `taskflow(action="resume")`의 auto-dispatch는 **플로우 전체**를 스캔합니다(이번에 unlock한 하류만이 아님): `newly_ready ∪ all_ready`를 하나의 제한된 동시 wave로 dispatch합니다. 이로써 예전부터 ready였지만 이름이 지정되지 않은 형제 브랜치도 시작됩니다.  이미 dispatched된 step은 걸러지고 플로우 락 안에서 다시 확인되므로 이중 spawn은 없습니다.
- step은 `auto: false`(기본 `true`)로 자동 디스패치를 옵트아웃할 수 있습니다: 의존성이 충족되어도 plan/resume/replan/update_steps가 해당 step을 건너뛰어 메인 에이전트 검토 체크포인트로 `READY` 상태를 유지합니다. `taskflow(action="wait_all")`와 완료 drain 힌트는 이를 `Manual dispatch checkpoint`로 표시합니다. 상류 결과를 검토하고(필요하면 `update_steps`로 task 조정) `taskflow(action="dispatch", step_ids=[...])`를 명시적으로 호출해 시작하세요. 명시적 dispatch만이 `auto: false` step을 시작하는 경로입니다.
- `taskflow(action="complete_step")`은 **메인 실행자 경로**입니다: 메인 에이전트가 READY 단계를 직접 수행했을 때(예: 모든 자식 명령이 거부되는 호스트), 결과를 `executor="main"`으로 기록하고 단계의 `response_schema`를 먼저 검증하며, 성공할 때만 의존 단계를 unlock합니다. dispatched 단계는 거부되며(resume 담당) CompletionJudge 판정은 여기서 소비되지 않습니다——`failed` 판정은 자식 재dispatch이기 때문입니다. 플로우 수준 finish 게이트는 그대로 적용됩니다.
- TaskFlow board reminder는 모델 조치가 필요한 작업만 강조합니다: 영속화된 `last_spawn_error`가 있는 ready step은 `dispatch failed: s1(...) — retry via taskflow(action='dispatch', step_ids=['s1'])`로 나열하고, 일반 ready는 중립적인 `ready: N` 개수만 표시합니다(dispatch 안내 없음——자동 dispatch가 시작하며 `auto: false` 체크포인트는 `wait_all` / 완료 drain이 이벤트 기반으로 알립니다). blocked step은 개수와 `block_reason`을 보여 주고(DAG 의존이 원인이면 `waiting on upstream: <dep>` 추가), `next:` 힌트에도 상태가 붙습니다. cooldown이 `TASKFLOW_INFRA["taskflow_reminder_cooldown_when_ready"]`(1)로 짧아지는 것은 spawn 실패 또는 결정이 필요한 blocked step(`block_reason` 기록됨. 상류 대기만이면 실행 중 정상 상태)이 있을 때뿐입니다. 그 외에는 평소 5턴이며 `only_if_changed`는 동일한 board의 재주입을 계속 억제합니다.
- **플래너 제약 전파와 가드:** `taskflow_plan` / `taskflow_replan`은 전체 원본 작업의 명시적 하드 제약(`---` 하네스 래퍼 꼬리 포함; `read_current_user_task`는 16k 상한에서도 제약이 남도록 유계 head+tail 유지)을 플래너/replan prompt와 각 자식 작업의 `## Hard constraints (authoritative)` 블록으로 전달합니다. 파싱 후 두 경로 모두 `reduce_transitive_deps()`를 호출해 중복된 전이적 `depends_on`만 제거(진짜 다이아몬드는 보존)하므로 `step-3 depends_on=[step-1, step-2]`가 `[step-2]`가 되어 같은 체인에 남습니다. `validate_plan_against_constraints()`는 하드 제약으로 금지된 commit/테스트 작성 단계, 독립 분기 간 겹치는 `allowed_paths`, 단일 파일 과분할을 거부하고 위반 시 한 번 수정 재시도 후에도 위반이면 플로우를 생성/수정하지 않고 오류를 반환합니다(`taskflow_plan`의 기본 `max_steps=8`과 prompt 규칙은 변경 없음).
- `taskflow(action="create")`는 중복된 **비터미널** `flow_id`를 멱등 성공(revision + status)으로 반환합니다. 터미널 플로우나 다른 세션이 소유한 id는 계속 오류입니다.
- 수동 `taskflow(action="dispatch")`와 plan/resume/replan/update_steps의 auto-dispatch wave는 `_dispatch.flow_dispatch_lock(flow_id)`를 공유합니다: read → validate → spawn → persist 전체를 플로우 단위로 직렬화하고, wave는 락 획득 후 각 step이 여전히 `ready`인지 다시 확인합니다. 락은 **프로세스 로컬**입니다(단일 백엔드 프로세스, TaskFlow는 main-only). 다중 프로세스 배포에는 DB lease가 필요합니다.
- **선형 체인 세션 재사용**(항상 활성; `chain_max_steps`=4, `chain_max_tokens`=5000000): `taskflow(action="plan")` / `update_steps` / `replan` 시 직렬 DAG 구간(입도 > 1, 출도 > 1, 또는 스텝 상한에서 분할)에 `chain_id` / `chain_position`(`head` / `intermediate` / `tail`)을 부여합니다. 체인마다 하나의 자식 세션을 `chain_session_keys`에 저장하고, 후속 step은 `continue_subagent_session`으로 같은 세션에서 새 run(새 `run_id` / generation, 같은 checkpoint)을 시작합니다. 분기 자식은 `skip_inherited_marks` + `fork_from_session_key`로 부모 checkpoint를 포크하고(상속 메시지가 `min(int(window * 0.60), window - 2 * max_output)` 토큰에 도달하면 dispatch가 fork 전용 압축 스냅샷 하나를 만들어 선행 세션 키의 프로세스 내 유계 LRU에 캐시합니다. 형제 분기는 이를 재사용하고 선행 checkpoint/컨텍스트는 다시 쓰지 않으며, 실패 시 원본 fork 메시지로 페일오픈합니다), 합류 노드는 새로 spawn하며, `chain_max_tokens`를 넘은 step은 새 세션으로 롤오버합니다(`chain_retired_session_keys`). auto-resume과 결과 멱등성은 `(flow_id, step_id)`로 라우팅하며, `find_runs_by_child_session_key`는 generation 순서의 기록을 반환합니다. 증거 레코더는 `step_id`를 기록하고, `verify_step_evidence`는 run-id turn 스코프로 각 run의 도구 호출을 분리합니다. 정리는 체인 종료(및 분기 자식 dispatch 완료) 전까지 checkpoint를 보존한 뒤 `prune_session_checkpoints`로 정리합니다. judge/schema 재시도는 같은 세션을 계속하고, timeout/crash 교체는 새 세션을 할당합니다.
- **mutating 반복 측정(2026-10-22):** 225개 checkpoint 스레드, 204개 도구 호출 — 122 `ast_grep_search`, 34 `terminal`, 23 `execute_code`, 10 `explore`, 5 `ast_grep_rewrite`, 5 `question`, 3 `write_file`, 1 `python_repl`, 1 `sessions_spawn` — 연속 동일 이름 + 동일 인자의 성공 mutating 호출은 **0건**이었습니다. 따라서 `ToolCallSignature` 미들웨어를 추가하지 않았고, `ToolGuardrails`가 계속 루프 감지를 담당합니다. 실제 반복이 텔레메트리로 확인될 때만 mutating 카운터를 재검토합니다.

출처: `agent/tools/taskflow/tools/_dispatch.py`, `agent/tools/taskflow/tools/taskflow_plan.py`, `agent/tools/taskflow/tools/taskflow_create.py`, `agent/tools/taskflow/tools/taskflow_dispatch.py`, `agent/tools/taskflow/tools/taskflow_resume.py`, `workspace/prompt_builder.py`, `agent/middlewares/reminder_catalog/`; 테스트: `tests/agent/tools/taskflow/test_no_double_dispatch.py`, `tests/agent/tools/taskflow/test_plan_replan_loop.py`, `tests/agent/tools/taskflow/test_concurrent_dispatch.py`, `tests/agent/tools/taskflow/test_taskflow_plan_auto_dispatch.py`, `tests/agent/tools/taskflow/test_taskflow_resume_all_ready.py`, `tests/agent/middlewares/test_taskflow_reminder_ready.py`.

## 🧩 역할별 모델과 이기종 judge

- `SUBAGENT_LLM_*`는 두 기능 모드(`executor` / `explore`)가 공유하는 유일한 모델 패밀리입니다. 패밀리를 설정하면(provider 또는 api_base, 또는 `MODEL_LOCAL=true`로 MAIN 모델의 로컬 GGUF 재사용) 모든 자식이 그 패밀리를 쓰고, **비어 있으면** 역할 정의 티어(`model_tier: auxiliary`)를 유지합니다. 이전 역할별 키(`EXECUTOR_LLM_*` / `RESEARCHER_LLM_*` / `LIBRARIAN_LLM_*` / `EXPLORE_LLM_*`)는 마이그레이션 폴백으로만 읽습니다.
- 자식 모델 우선순위는 세션 모델 profile → 이름 지정 model override → **설정된** `SUBAGENT_LLM_*` 패밀리 → 역할 모델 티어 → depth 역할입니다. 출력 상한 해석과 영속화되는 구조화 출력 열화 키도 이 순서를 반영하며, spawn 로그와 1개의 `subagent_model` trajectory 이벤트가 실제 모델과 출처(`role_profile` / `model_override` / `role_family` / `tier_*` / `depth_*`)를 기록합니다.
- `GET /sherry-config/model-roles`는 각 judge/역할의 `{family, configured, local, source, effective_provider, effective_model, max_output_tokens}`를 반환합니다. 모델 설정 탭은 단일 서브에이전트 모델 패밀리를 일반 모델 profile 카드로 렌더링하고(연결 테스트 포함) "역할 기본 티어 유지" 배지와 유효 모델 줄을 보여 줍니다.
- 이기종 judge: CompletionJudge는 `AUXILIARY_LLM_*`(CJ_LLM 패밀리 없음), 옵트인 1–10 자기 평가는 `TASKFLOW_LLM_*`(미설정 시 보조), 실행자는 `SUBAGENT_LLM_*` 패밀리 또는 티어를 씁니다. judge를 실행자와 다른 패밀리로 두면 동일 원인의 맹점(같은 모델이 같은 입력에서 같은 방식으로 틀림)을 줄일 수 있습니다. 강제는 없으며, 비어 있으면 상속 관계는 이전과 같습니다.

## ⚙️ 설정 레지스트리

모든 조정 값은 `config/features/` 아래에 있으며, 이는 **객체별 `TypedDict` 패키지**입니다 — 단일 거대 모듈이 아닙니다. 세 부분으로 나뉩니다:

| 부분 | 내용 |
| :--- | :--- |
| `config/features/agent_side/` | **62**개 에이전트 측 설정 모듈(미들웨어, 도구, LLM 클라이언트, 메모리, TaskFlow, 도구 병렬 안전) |
| `config/features/infra_side/` | **33**개 인프라 측 설정 모듈(서버, 로그인, 큐, 스킬, 컨텍스트 엔진, 런타임, 웹 검색, 모델 가격, 로컬 모델 다운로드, 로컬 모델 daemon, 로그 보존, WS 속도 제한) |
| `config/features/_env.py` | 유일한 공유 환경 헬퍼 |

각 모듈은 `class XxxConfig(TypedDict)`와 모듈 수준 상수 `XXX: XxxConfig = {…}`를 정의합니다. 환경 인식 모듈은 빌더 `def _build_xxx(env: Mapping[str, str] | None = None) -> XxxConfig`를 정의하고 `env or os.environ`을 읽어 임포트 시 상수를 구체화합니다. 환경 헬퍼는 `_env_int(name, default, env)`(`config/features/_env.py:9`)이며, `1/true/yes/on`과 `0/false/no/off/""`를 받아들이고 예외를 던지지 않습니다.

레지스트리는 현재 **95개 feature 객체를 보유합니다 — 에이전트 측 62 + 인프라 측 33 — 각 패키지 `__init__.py`를 통해 재수출되고 `config/features/__init__.py`가 집계하므로, 소비자는 절반 또는 전체 레지스트리를 한 곳에서 임포트할 수 있습니다. 소비 코드는 상수를 임포트해 직접 인덱싱합니다(예: `ITERATION_BUDGET["default_max_iterations"]`). `get_feature`/`load_feature` 접근자는 없습니다. `config/__init__.py:38-39`는 `GATEWAY`에서 `API_HOST`/`API_PORT`를 파생합니다.

이 문서와 가장 관련 있는 상수:

| 설정 객체 | 필드 | 값 |
| :--- | :--- | :--- |
| `TASKFLOW_INFRA`(`agent_side/taskflow_infra.py`) | `busy_timeout_ms` | 5000 |
| | `init_wait_timeout_s` | 10.0 |
| | `persist_max_attempts` | 3 |
| | `wait_all_min_poll_interval_seconds` | 0.05 |
| | `wait_all_default_timeout_seconds` | 300.0 (사용 중단된 폴백; wait_all 기본 0 = DAG 임계 경로) |
| | `wait_all_default_poll_interval_seconds` | 0.5 |
| | `waiting_timeout_hours` | 24 |
| | `max_steps_per_flow` | 20 |
| | `max_flows_per_session` | 20 |
| `MODEL_PRICING`(`infra_side/model_pricing.py`) | `model_pricing_per_m_tokens` | `glm-5` / `deepseek-chat` / `kimi-latest` / `_default` |
| | `budget_warn_threshold` | 0.80 |
| `SUMMARIZATION`(`agent_side/summarization.py`) | `prune_protect_tokens` | 40000 |
| | `prune_min_reduction_tokens` | 5000 |
| | `protected_tools` | `{"memory", "skill_view", "skill_list"}` |
| `MES_MEMORY`(`infra_side/mes_memory.py`) | `busy_timeout_s` / `connect_attempts` | 10.0 / 5 |

## 🏗️ 아키텍처 다이어그램

```
                    ┌────────────────────────────────────────────────────────┐
                    │              agent/wrapper/ registry                   │
                    │  apply_graph_wrappers() → innermost-first chain:       │
                    │  RepetitionGuardWrapper → ContextLimitGuardWrapper     │
                    └───────────────────────────┬────────────────────────────┘
                                                │ wraps the compiled graph
                          ┌─────────────────────▼────────────────────────┐
                          │                MAIN AGENT                     │
                          │  create_agent + middleware chain             │
                          └───────────────┬──────────────────────────────┘
                                          │
        ┌─────────────────────────────────┼─────────────────────────────────────────┐
        ▼                                 ▼                                         ▼
┌───────────────────┐          ┌──────────────────────┐                 ┌────────────────────────┐
│ taskflow_* tools  │          │  memory tool         │                 │ prompt_builder         │
│ (14, main_only)   │          │  add/replace/remove  │                 │ build_system_prompt    │
└────────┬──────────┘          └──────────┬───────────┘                 └───────────┬────────────┘
         │                                │                                         │
         ▼                                ▼                                         ▼
┌───────────────────┐          ┌──────────────────────┐                 ┌────────────────────────┐
│ TaskFlow store    │          │ MemoryStore (L1)     │                 │ ─ MEMORY/USER snapshot │
│ task_flows (WAL)  │          │  agent/tools/        │                 │ ─ Pending TaskFlows    │
│ state_json DAG    │          │  memory.py           │                 │ ─ Last Session         │
│ + retry/validation│          │                      │                 │                        │
└────────┬──────────┘          └──────────────────────┘                 └────────────────────────┘
         │ dispatch_child()                                                       ▲
         ▼                                                                        │ continuity json
┌───────────────────┐     announce/settle     ┌────────────────────────┐           │
│ child subagent    │ ──────────────────────▶ │ taskflow(action="resume")        │           │
│ sessions          │                         │ (+ token_usage budget) │           │
└───────────────────┘                         └───────────┬────────────┘           │
         │                                                │                        │
         │ drain                                          │                        │
         ▼                                                │                        │
┌──────────────────────────────┐                          │                        │
│ SubagentCompletionDrain      │                          │                        │
│ _backflow_shared_memory      │                          │                        │
└──────────────────────────────┘                          │                        │
         ┌────────────────────────────────────────────────┘                        │
         ▼                                                                         │
┌──────────────────────────────┐    every sweep    ┌───────────────────────────┐   │
│ SUBAGENT SWEEPER             │◀─────────────────▶│ Summarization middleware  │   │
│ _expire_overdue_taskflows    │                   │ prune → summary           │   │
│ _scan_stale_waiting_taskflows│                   │ (+TaskFlow)               │   │
└──────────────────────────────┘                   │                           │   │
                                                   └───────────┬───────────────┘   │
                                                               │ clear_session      │
                                                               ▼                    │
                                                   ┌───────────────────────────┐    │
                                                   │ session_continuity JSON   │────┘
                                                   └───────────────────────────┘
```

컴파일된 그래프는 **`agent/wrapper/`** 패키지가 래핑하며, 이 패키지가 가드를 소유합니다. `agent.wrapper.registry`는 프로세스 전역의, 순서가 있고 플러그 가능한 체인(`register_graph_wrapper`, `unregister_graph_wrapper`, `apply_graph_wrappers`, `reset_graph_wrappers`)을 노출하며, `GraphWrapperFactory` 항목은 **최내곽 우선**으로 적용됩니다. 기본 항목은 `RepetitionGuardWrapper(phantom_stream_guard=True)`, 다음 `ContextLimitGuardWrapper(context_window=main_llm_max_tokens)`입니다. 스트림 반복 가드는 `agent/wrapper/repetition_guard.py`, 컨텍스트 윈도 가드는 `agent/wrapper/context_limit.py`에 있습니다. **메모리 역류**는 `agent/middlewares/subagent_completion_drain/core.py`의 `SubagentCompletionDrainMiddleware`가 수행합니다.

## 📚 API 레퍼런스

### TaskFlow 도구

| 도구 | 시그니처 | 반환 |
| :--- | :--- | :--- |
| `taskflow(action="create")` | `(flow_id, description="", initial_state=None, session_id, deadline_hours=None)` | 생성된 id/상태/리비전(+ 데드라인) |
| `taskflow(action="run_task")` | `(flow_id, task, label=None, expected_revision=None, depends_on=None, validation_criteria=None, retry_policy=None, session_id)` | 디스패치된 단계, 또는 미충족 의존이 있는 `blocked` |
| `taskflow(action="dispatch")` | `(flow_id, step_ids, expected_revision=None, session_id)` | 디스패치된 step id + 리비전 |
| `taskflow(action="wait_all")` | `(flow_id, poll_interval_seconds=0.5, session_id)` | 전체 flow 대기 보고서(임계 경로 자동 타임아웃; 자동 디스패치 wave와 재시도 대체 추적; 완료·중단·타임아웃 부분 보고서)
| `taskflow(action="resume")` | `(flow_id, child_session_key="", result="", expected_revision=None, token_usage=None, validation_criteria=None, auto_dispatch=True, session_id)` | 재개 상태, 언락된 id, 모든 ready step 자동 dispatch(하류 + 형제), 단계 상태 카운트, 기준 에코, 판정기 판정, 재시도 노트 |
| `taskflow(action="complete_step")` | `(flow_id, step_id, result, step_outcome="success", structured_result=None, expected_revision=None, session_id)` | 단계의 새 상태, unlock된 id, 상태 카운트. `response_schema`를 먼저 검증하고 `executor=main` 기록 |
| `taskflow(action="set_waiting")` | `(flow_id, wait_reason="", expected_revision=None, session_id)` | waiting 상태 + 리비전 |
| `taskflow_inspect(action="summary")` | `(flow_id, session_id)` | 대기/데드라인 상태를 포함한 전체 flow 상태 |
| `taskflow_inspect(action="progress")` | `(flow_id, session_id)` | 완료율, 내역, 진행 중 단계, 다음 단계, 예상 남은 시간 |
| `taskflow(action="budget")` | `(flow_id, action="query", token_budget=None, expected_revision=None, session_id)` | 예산 보고서, 또는 설정 확인 |
| `taskflow_inspect(action="list")` | `(status_filter="active", session_id)` | 이 세션의 보드(`active` / `all` / 상태 이름) |
| `taskflow(action="finish")` | `(flow_id, summary="", expected_revision=None, session_id)` | 종단 `done`(4개 게이트; evidence_reconciliation Phase 1 원장 읽기는 불가독 시 `evidence_unavailable`로 하드 거부, 리플레이·Phase 2 포크는 페일오픈) |
| `taskflow(action="replan")` | `(flow_id, reason="", blocked_step_id=None, keep_done=True, auto_dispatch=True, session_id)` | 목표 + 완료 결과 + 실패 사유로 **미완료** 단계 재생성(완료/실행 중은 유지, 변경된 단계의 하류는 blocked로 복귀, 새 ready 단계는 `auto_dispatch=false` 또는 step `auto: false` 제외 자동 디스패치, 플로우당 ≤ 3회) |
| `taskflow(action="update_steps")` | `(flow_id, steps, expected_revision=None, auto_dispatch=True, session_id)` | 단계 목록 전체 교체; 의존성이 충족된 ready 단계는 `auto_dispatch=false` 또는 step `auto: false` 제외 자동 디스패치 |
| `taskflow(action="plan")` | `(goal, flow_id="", context=None, max_steps=8, session_id)` | 목표를 의존성 순서의 새 플로우로 분해; 초기 ready 형제 step은 자동 dispatch(`auto: false` step 제외) |
| `taskflow(action="fail")` | `(flow_id, reason="", expected_revision=None, session_id)` | 종단 `failed` |
| `taskflow(action="cancel")` | `(flow_id, reason="", expected_revision=None, session_id, rollback_files=True)` | 종단 `cancelled`; 미완료 step은 모두 `cancelled`가 되고(done 유지), 기본적으로 flow 기간의 파일 변경을 시작 체크포인트로 롤백합니다(flow evidence가 있으면 precise, 없으면 전체 shadow 윈도우). `rollback_files=false`면 파일을 유지합니다. dispatched 자식은 kill되지 않으므로 실행 중인 자식이 있으면 `false` 권장(또는 먼저 kill/대기) |

### memory 도구 액션

| 액션 | 시그니처 | 반환 |
| :--- | :--- | :--- |
| `add` / `replace` / `remove` | `memory(action, target="memory"\|"user", content, old_text)` | JSON 성공/오류 |

### 주요 함수와 상수

| 심볼 | 위치 | 역할 |
| :--- | :--- | :--- |
| `TaskFlowStatus` / `StepStatus` | `agent/tools/taskflow/config.py:11,21` | 라이프사이클 / DAG 열거형 |
| `update_flow` | `agent/tools/taskflow/registry/store_sqlite.py` | 낙관적 잠금 세션 범위 변경 |
| `get_active_flows_sync` | `agent/tools/taskflow/registry/store_sqlite.py` | 세션 범위 활성 flow 읽기(SQL `session_id` 필터) |
| `get_overdue_flows` / `get_waiting_flows` | `store_sqlite.py` | sweeper 쿼리(의도적으로 세션 간) |
| `deps_satisfied` / `unlock_dependents` | `agent/tools/taskflow/tools/_shared.py:115,153` | DAG 전환 |
| `update_flow_with_conflict_retry` | `_shared.py:191` | 생성된 자식을 잃지 않는 영속화 |
| `_expire_overdue_taskflows` | `agent/tools/subagent/registry/sweeper.py:123` | 데드라인 집행 |
| `_scan_stale_waiting_taskflows` | `sweeper.py:154` | 유휴 감지 마커 |
| `_get_taskflow_context_sync` | `agent/middlewares/summarization/core.py:122` | 요약 조정 |
| `_build_taskflow_block` | `workspace/prompt_builder.py:145` | 자동 재개 프롬프트 블록 |
| `prune_tool_outputs` | `pub/func/message/tool_output_prune.py:104` | 도구 출력 한 줄 요약 |
| `auto_save_on_session_end` | `context_engine/session_continuity.py:117` | 연속성 저장 훅 |
| `append_entries` | `agent/tools/memory.py` | `memory` / `user` 대상 일괄 추가(facts는 초과 시 사용량 기준 축출) |
| `get_all_flows_sync` | `agent/tools/taskflow/registry/store_sqlite.py` | 세션 보드 읽기(SQL `session_id` 필터) |
| `classify_failure` / `should_retry_failure` | `agent/tools/taskflow/tools/_retry.py:56,103` | 실패 분류 |
| `plan_settled_retries` / `persist_retry_actions` | `agent/tools/taskflow/tools/_retry.py:218,273` | wait_all 재시도 계획/영속화 |
| `_backflow_shared_memory` | `agent/middlewares/subagent_completion_drain/core.py:93` | 메모리 역류 조정 |
| `judge_completion` | `agent/tools/subagent/spawn/completion_judge.py` | 통합 서브에이전트 완료 게이트(결정적 사실 확인 + 보조 LLM `done` / `continue`) |
| `collect_evidence_summary` | `agent/tools/taskflow/evidence_collector.py:22` | 판정 프롬프트용 evidence 요약 |
| `apply_graph_wrappers` | `agent/wrapper/registry.py:69` | 플러그 가능한 그래프 래퍼 체인 |

### step의 skill 바인딩(`skills`)

step은 `skills: ["browser", "code-wiki"]`를 선언할 수 있습니다. dispatch 시 시스템이 각 스킬의 SKILL.md를 — cron과 같은 `[IMPORTANT: The user has invoked the "X" skill…]` 헤더로 감싸 — task 텍스트 앞에 붙입니다. 그래서 **자식 에이전트**가 스킬 지시를 직접 받고, 오케스트레이터는 중계만을 위해 자기 컨텍스트에서 `skill_view`를 할 필요가 없습니다(LLM 재서술도 없음). 순서는 스킬 → step task → `## Upstream Results` → 입력 파라미터 → judge 피드백. 더 이상 로드되지 않는 바인딩(스킬 삭제/개명)은 로그 후 건너뛰고 step은 그대로 dispatch됩니다(fail-open). 이 전처리는 공유 task 텍스트 빌더 안에 있어 모든 dispatch 경로(dispatch / run_task / resume / auto-dispatch / retry)가 이를 갖습니다. `taskflow(action="plan")`의 플래너가 이 필드를 낼 수 있고, `taskflow(action="update_steps")`가 기존 step에 추가·변경할 수 있습니다. 로드 시 사용 텔레메트리가 +1 되고(curator가 그 스킬을 active로 봅니다), 조립된 프롬프트는 cron과 동일한 경고 전용 주입 스캔을 받습니다.

### 합성 집계(`aggregate_deps`)

`taskflow(action="run_task", aggregate_deps=true)`는 의존성 결과를 `## Upstream Results` 블록으로 디스패치 작업에 덧붙이는 합성 단계를 표시합니다. `build_task_with_dep_results(step, steps, results)`는 `depends_on` 순서로 각 의존성의 `child_session_key`를 flow의 `{child_session_key, result, result_hash}` 레코드와 대조하고, 결과가 없으면 `no result recorded` 자리표시자로 폴백합니다. 집계는 재디스패치마다 안정적인 결과에서 다시 도출되므로 저장된 단계 작업은 절대 재작성되지 않습니다. 플래그를 생략하면 기존 디스패치 텍스트가 그대로 유지됩니다. **join 스텝**(`depends_on` 길이 >= 2)은 `TASKFLOW_INFRA["join_handoff_enabled"]`가 켜져 있으면(기본 켜짐) `"aggregate_deps": false`를 명시하지 않는 한 이 handoff가 자동으로 추가됩니다. 주입되는 블록에는 상한이 있습니다: 의존성마다 `aggregate_result_per_dep_max_chars`(4000)자, 블록 전체는 `aggregate_result_total_max_chars`(16000)자까지이며 `depends_on` 순서의 water-filling으로 배분합니다. 초과분은 head+tail로 잘라내고 얼마나 잘렸는지를 눈에 보이는 마커로 표시합니다(받는 쪽은 서브에이전트라 flow의 results를 스스로 읽을 수 없습니다). 상한 안에 드는 결과는 기존 텍스트와 바이트 단위로 동일합니다.

## 🧪 테스트

TaskFlow 스위트는 `tests/agent/tools/taskflow/`에 있습니다(48개 `unit` 테스트 파일 + 공유 `conftest.py`):

| 테스트 파일 | 커버 내용 |
| :--- | :--- |
| `test_store_sqlite.py` | CRUD, 리비전 증가, 낙관적 동시성 충돌, WAL, 동기 접근자, active/waiting/terminal 필터 |
| `test_step_graph.py` | `deps_satisfied`, `mark_step_done`, `unlock_dependents`, 레거시 상태 파생, 자기 의존 가드 |
| `test_summary_dag.py` | `taskflow_inspect(action="summary")`의 DAG 렌더링 |
| `test_resume_dag.py` | 재개로 done 표시, 후속 언락, 부분 완료, 멱등 무동작 |
| `test_taskflow_resume_all_ready.py` | resume이 플로우 전체를 스캔: unlock된 하류 + ready 형제, 옵트아웃, 이중 spawn 없음, 부분 실패 |
| `test_taskflow_plan_auto_dispatch.py` | plan이 초기 ready 집합을 자동 dispatch, 의존 step은 blocked 유지, 옵트아웃, fail-open, finish dag_completeness 폴백 |
| `tests/agent/middlewares/test_taskflow_reminder_ready.py` | spawn 실패/blocked attention과 쿨다운, 호출 가능 쿨다운, ready 필터 |
| `test_taskflow_tools.py` | 재시작을 넘는 create→run→resume→finish, 충돌, 종단 전환 |
| `test_taskflow_dispatch.py` | 일괄 디스패치, 전부 아니면 전무 검증, 배치 중간 실패 영속화 |
| `test_dag_e2e.py` | 프로세스 재시작을 넘는 완전 병렬 DAG flow |
| `test_conflict_persistence.py` | 충돌 후 생성된 자식 영속화, 재시도 소진 |
| `test_taskflow_wait_all.py` | 자동 디스패치 wave를 넘는 전체 flow 대기, 타임아웃 부분 보고서, 무관한 살아있는 자식 |
| `test_run_task_dag.py` | 블록 등록, 충족 후 디스패치, 알 수 없는 의존 오류 |
| `test_taskflow_progress.py` | 완료율/내역/다음 단계/예상 남은 시간/waiting |
| `test_token_budget.py` | 토큰 집계, 비용 계산, 예산 조회/설정/경고/초과 |
| `test_deadline.py` | `deadline_hours`, 요약 렌더링, sweeper 만료 |
| `test_idle_detection.py` | active/stale 대기 상태, sweeper 마커, 살아있는 자식 건너뛰기 |
| `test_retry_policy.py` | 정책 검증, 실패 분류, 재디스패치, 소진 |
| `test_validation.py` | 기준 저장, 판정기 판정(`done`/`failed`), 덮어쓰기, 페일오픈 |
| `test_completion_judge.py` | CompletionJudge 응답 파싱, 하드 모순 FAILED, `done`으로의 페일오픈, 프롬프트 조립 |
| `test_resume_with_judge.py` | `taskflow(action="resume")` + 판정기: done/failed, 재시도 피드백 주입, 예산 소진, on_judge_error |
| `test_evidence_collector.py` | 판정 프롬프트용 evidence 요약 렌더링; staleness는 이후 `stale` 행에서 파생 |
| `test_finish_gate.py` | 완료 게이트 dag_completeness / unresolved_steps / evidence_reconciliation: DAG 완전성, blocked 단계, 실패/stale evidence |
| `test_chain_smoke.py` | 판정기 → 재시도 피드백 → goal loop → 완료 게이트 통합 스모크(stub 보조 LLM) |
| `test_taskflow_list.py` | 세션 보드 렌더링, 상태 필터, 마지막 활동 타임스탬프 |
| `test_index_audit.py` | SQLite 인덱스 업그레이드 경로와 쿼리 플랜 감사 |
| `test_update_steps.py` | 단계 목록 전면 교체: 추가/삭제/재작성/재정렬과 dispatched/done 안전 규칙 |

교차 스위트: `tests/agent/middlewares/test_lt5_memory_backflow.py`(완료 배출 시 메모리 조정), `tests/agent/middlewares/test_subagent_completion_drain_reminder.py`(완료 캐리어 검증 게이트), `tests/agent/middlewares/test_completion_drain_gate.py`(무조건적 프로그램 게이트), `tests/agent/tools/subagent/test_completion_judge.py` + `test_goal_loop.py`(완료 판정기와 유계 goal loop), `tests/agent/tools/test_evidence_auto_record.py` + `test_evidence_stale.py` + `tests/agent/tools/pub_base/test_evidence_ledger.py`(evidence 기록, stale 이벤트, 원장 뷰), `tests/context_engine/test_session_continuity.py`(연속성 저장/프롬프트), `tests/agent/middlewares/test_plan_continuation.py`(턴 종료 연속), `tests/pub/func/message/test_tool_output_prune.py`(한 줄 요약), `tests/workspace/test_prompt_builder_taskflow.py`(보류 흐름 프롬프트 주입), `tests/server/test_session_project.py`(프로젝트 디렉터리 바인딩: 보류/승격, 부팅 워밍), `tests/server/test_project_files.py` + `tests/agent/tools/test_session_project_root.py`(파일 브라우저의 `resolve_within` 게이트를 도구 경계에서 재실행).

표준 uv/pytest 도구로 이 영역만 실행:

```bash
uv run pytest tests/agent/tools/taskflow -q
uv run pytest tests/context_engine/test_session_continuity.py -q
uv run pytest tests/pub/func/message/test_tool_output_prune.py -q
```

전체 프로세스 격리 스위트에는 `uv run python tests/run_tests_split.py`를 사용합니다(Group A는 `unit` 파일, Group B는 `module`/`integration` 파일 실행).

## ⚠️ 알려진 한계

- **`done` 자체가 성공은 아닙니다.** 단계의 `done`은 "결과가 주입되었고 그 단계에 설정된 품질 게이트를 모두 통과했다"는 뜻입니다. 기대가 아무것도 설정되지 않은 경우(`response_schema`, `judge_criteria`/`validation_criteria`, `retry_policy`)에는 "결과가 주입됨"으로 퇴화하므로, 오류를 보고한 자식도 `done`이 되어 후속을 언락할 수 있습니다. 기대를 선언하거나 `step_outcome="failure"`를 선언하면 폐루프가 이를 잡습니다 — `failed` / `skipped` / `cancelled`는 이제 실제 단계 상태이고, 실패는 의존 단계를 언락하지 않으며, `taskflow(action="finish")`도 미해결 단계를 남긴 채 완료하지 않습니다.
- **`taskflow(action="wait_all")`은 설계상 전체 flow 범위입니다.** 주어진 flow에 디스패치된 단계가 남지 않을 때까지(자동 디스패치 wave와 재시도 대체를 추적), 종단 상태가 될 때까지, 또는 타임아웃까지 기다립니다. 폴링 대상은 여전히 그 flow의 자식 세션뿐이며, 알 수 없거나 이미 정리된 run은 정착으로 간주합니다. "모든 활성 flow 대기" 전역 프리미티브는 없습니다.
- **유휴 감지는 권고용입니다.** sweeper는 `stale_detected_at` / `stale_child_session_key`를 `wait_json`에 찍지만 오래된 `waiting` flow를 자동 실패시키지 않습니다. 사람이나 모델이 마커에 따라 조치해야 합니다.
- **연속성은 채널 의존입니다.** `build_continuity_prompt`는 channel id와 chat id를 모두 요구하므로, 채널 바인딩이 없는 세션은 연속성 블록을 받지 못합니다. 저장소는 디스크의 키별 JSON이며 데이터베이스가 아닙니다.
- **활성 flow 스캔이 3중 중복입니다.** `prompt_builder._build_taskflow_block`, `summarization._get_taskflow_context_sync`, `session_continuity._get_active_taskflow_ids_sync`가 같은 쿼리를 독립적으로 구현합니다. 동기화를 유지해야 합니다.
- **레지스트리 규모는 95입니다.** 설정 레지스트리는 95개 feature 객체(에이전트 측 62 + 인프라 측 33)를 보유합니다. 인프라 측 계약 테스트는 그중 21개(GATEWAY + 20개 데이터 기반 케이스)를 커버하고 `DESKTOP_AGENT`, `MODEL_PRICING`, `HTTP_CLIENT`, `FILE_BROWSER`, `TRAJECTORY`, `SESSION_DIRS`, `WEB_SEARCH_CONFIG`, `MODEL_DOWNLOADS`, `LOCAL_DAEMONS`, `LOGS`, `WS_RATE_LIMIT`, `WASM_PLUGINS`를 빠뜨립니다(기본값은 전용 테스트 또는 각 feature의 테스트 스위트가 커버합니다).
- **패키지 재수출 누락.** `agent/tools/taskflow/__init__.py`는 11개 이름만 재수출합니다. `taskflow(action="dispatch")`와 `taskflow(action="wait_all")`은 `build_taskflow_tools()`로 도달할 수 있지만 패키지 `__all__`에서 빠져 있습니다.
- **TaskFlow 블록은 LLM 프롬프트 전용입니다.** LLM 실패 시 사용하는 결정론적 폴백 요약에는 `## Current TaskFlow State`가 없습니다.
- **토큰 회계는 호출자 제공입니다.** 비용은 `taskflow(action="resume")`가 `token_usage` 딕셔너리를 받을 때만 계산됩니다. 없이 주입된 단계는 토큰 0, 비용 0에 기여합니다.
- **기준이 있으면 결과 검증은 판정기가 수행합니다.** 기준을 가진 단계는 재개 시 TaskFlow 결정 모델의 단계 판정기(`TASKFLOW_LLM_*`, 미설정 시 보조 LLM)가 심사합니다: `retry`는 단계 자체의 재시도 예산 안에서 재디스패치하고, `block`(또는 예산 소진)은 단계를 `blocked`로 표시합니다. 판정기는 페일오픈이므로 모델 오류나 파싱 불가 응답은 `pass`로 강등됩니다 — 결과가 기준을 충족했다는 강한 보장은 없고, 단계 수용 전의 최선 노력 판정일 뿐입니다.
- **재시도 분류는 텍스트 기반입니다.** `classify_failure`는 결과 텍스트에 대한 부분 문자열 휴리스틱입니다: 패턴 표 밖의 표현으로 된 실패(또는 부정 표현에 가려진 실제 실패)는 재시도를 유발하지 않으며, 빈 `retry_on`은 분류된 모든 실패를 재시도합니다. `taskflow(action="wait_all")`은 결과 텍스트가 없는 죽은 자식을 분류할 수 없으므로, 예산이 남아 있는 한 항상 재시도 예산을 소비합니다.
- **`taskflow_inspect(action="list")`는 세션 범위입니다.** 전역 세션 간 보드는 없습니다: 모든 읽기가 소유 `session_id`로 SQL 필터링되므로 한 세션이 다른 세션의 flow를 열거할 수 없습니다. 격리 전 행(`session_id = ''`)은 세션 읽기에서 보이지 않지만 sweeper의 세션 간 데드라인/유휴 스캔은 해석합니다.
- **지식 저장은 계획 이름이 아니라 계획 아이덴티티를 키로 사용합니다.** 접근은 소유권 검사(`ownership.is_plan_associated()`: 세션의 `plan_ref`, todo의 `plan_ref`, 또는 `session_ids`에 해당 세션을 포함하는 boulder work)로 제어되고, 저장 디렉터리는 정규화된 계획 경로에서 파생됩니다 — `workspace/knowledge/plans/<plan_key>/`, `plan_key = sha1(리포지토리 루트 상대 경로)[:12]`, 각 디렉터리의 `meta.json`에 가독 `plan_name` / `plan_ref` 기록. **계획 파일이 다른** 같은 이름 계획은 두 세션에서 **물리적으로 격리**되며(각자 자신의 key 디렉터리에 기록), boulder `session_ids`로 **하나의 계획 파일**을 협업하는 세션은 같은 경로로 해석되어 하나의 디렉터리를 공유합니다. 계획 파일이 해석되지 않는 세션은 폴백 아이덴티티 `session-<sha1(session_id)[:8]>`에 기록합니다(전체 id 해시로 앞 8자가 같은 세션 id도 충돌하지 않음). 레거시 이름 키 디렉터리는 읽기 가능하게 유지되고, 쓰기는 항상 key 디렉터리에 기록됩니다. `clear_session`은 세션 전용 아이덴티티 디렉터리를 삭제하고 다른 세션과 공유된 계획은 유지합니다. 서브에이전트 경계는 그대로 절대적입니다 — `knowledge`는 `main_only`입니다. 하위 에이전트 핸드오프는 이 저장소로 결정적으로 흘러갑니다: 각 하위 run은 5필드 핸드오프(`run.completion.handoff`)를 보관하고, plan 추출은 **현재** plan 스냅숏으로 run을 필터링하며(cancelled/superseded 분기 제외, `resolved_position` 재매핑), 계층 트리를 깊이 우선으로 평탄화해 추출 LLM **전에** `handoff-tree.json`을 기록합니다(LLM이 중단되어도 원본 데이터 유지). task/plan 지식에는 `hard_constraints` / `failed_branches_tree` / `success_steps`(plan 계층은 `aggregate_success_steps`)가 추가되고, 하위의 `SummaryDoc`은 깊이 연동 예산으로 `failed_branches` / `success_steps`를 압축 너머로 유지합니다.
