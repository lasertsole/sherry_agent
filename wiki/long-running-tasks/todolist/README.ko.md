# TaskFlow 기반 계획 및 규율 레이어

[English](README.md) · [中文](README.zh.md) · **한국어** · [日本語](README.ja.md)

> 세션 범위의 경량 계획 및 규율 레이어로, 기존 TaskFlow 시스템 위에 구축됩니다. 이것은 **태스크 엔진이 아니며**, **DAG가 아니고**, **스케줄러를 구현하지 않습니다**. 세션 수준의 계획은 `todo` / `todo`로 관리됩니다 (시스템 프롬프트 주입을 통해 압축에 면역). 크로스 세션, 영구적, 서브에이전트를 디스패치하는 실행은 **TaskFlow**가 담당합니다 (`depends_on`, `blocked/ready/dispatched/done`, `taskflow(action="dispatch")`, `taskflow(action="wait_all")`). 두 레이어는 `flow_id` / `step_id`로 연결되며, 단일 상태에는 하나의 권위 소스만 있고 레이어 간 복제가 없습니다.

---

## 목차

- [TaskFlow와의 관계](#taskflow와의-관계)
- [설계 철학 및 핵심 원칙](#설계-철학-및-핵심-원칙)
- [아키텍처 개요](#아키텍처-개요)
- [데이터 레이어](data/README.ko.md)
  - [계획 파일 (workspace/sessions/<session_id>/plans/*.md)](data/README.ko.md#계획-파일-workspacesessionssession_idplansmd)
  - [Boulder 상태 (src/data/boulder.json)](data/README.ko.md#boulder-상태-srcdataboulderjson)
  - [증거 원장](../gates/evidence-ledger/README.ko.md)
  - [registry.db — 세션 수준 TODO 저장](data/README.ko.md#registrydb--세션-수준-todo-저장)
- [서비스 레이어](#서비스-레이어)
- [도구 레이어](#도구-레이어)
- [오케스트레이션 실행 레이어](#오케스트레이션-실행-레이어)
- [압축 보호 레이어](#압축-보호-레이어)
- [강제 레이어 E1–E7](enforcement/README.ko.md)
  - [E1: 시스템 프롬프트 강제 — orchestrator doctrine](enforcement/README.ko.md#e1-시스템-프롬프트-강제--orchestrator-doctrine)
  - [E2: 도구 설명 강제 — 형식 + 위임 규칙](enforcement/README.ko.md#e2-도구-설명-강제--형식--위임-규칙)
  - [E3: 계속 강제기 — 사후 클로저 코어 ★★](enforcement/README.ko.md#e3-계속-강제기--사후-클로저-코어-)
  - [E4: 전환 배리어 — 이중 보험](enforcement/README.ko.md#e4-전환-배리어--이중-보험)
  - [E5: 완료 검증 계약(프롬프트 전용; 런타임 게이트는 completion drain) ★★](enforcement/README.ko.md#e5-완료-검증-계약-)
  - [E6: 위임 라우팅 ★](enforcement/README.ko.md#e6-위임-라우팅-)
  - [E7: 의도 인식 및 가이던스 — 사전 트리거 ★★](enforcement/README.ko.md#e7-의도-인식-및-가이던스--사전-트리거-)
- [프론트엔드](#프론트엔드)

---

## TaskFlow와의 관계

### 2층 분업

| 차원      | 세션 계획/체크리스트                                         | 실행 흐름 (DAG)                                                                          |
| --------- | ------------------------------------------------------------ | ---------------------------------------------------------------------------------------- |
| 소유자    | 계획 및 규율 레이어 (본 문서)                                | TaskFlow (기존 시스템)                                                                   |
| 범위      | 단일 세션, 경량                                              | 크로스 세션, 영구적                                                                      |
| 상태      | todo의 content/status/priority/category/delegation           | step의 depends_on/status/child_session_key/results                                       |
| 영속화    | `registry.db` (`todos` 테이블)                                       | `registry.db` (`task_flows` 테이블) + flow `state_json`                                               |
| 주입 방식 | live state에서 매 턴 생성하는 `todo_block` system-reminder (압축 시 스냅샷 + 리셋) | 도구 반환 텍스트 (`taskflow_inspect(action="summary")` 재읽기)                                             |
| 주요 책임 | 계획, 가시성, 규율 강제 (E1–E7)                              | 의존성 충족, 블록/언록, 병렬 디스패치, 유계 대기, 결과 주입                              |
| 스케줄링  | 아니오                                                       | 예 (`taskflow(action="run_task")` / `taskflow(action="dispatch")` / `taskflow(action="wait_all")` / `taskflow(action="resume")`) |

한 줄 요약: **계획 및 규율 레이어는 "명확히 생각하기, 추적하기, 완료 강제하기"를 담당하고, TaskFlow는 "실제로 실행, 크로스 세션, 의존성 관리"를 담당합니다.**

### 경계: 무엇이 어디에 있는가

| 관심사                            | 권위 소스             | 설명                                                     |
| --------------------------------- | --------------------- | -------------------------------------------------------- |
| todo 완료 여부                    | `registry.db`            | `todo`만 todo 상태 변경 가능                        |
| step 완료 여부 / 의존성 충족 여부 | TaskFlow `state_json` | `taskflow(action="resume")`만 step을 `done`으로 표시하고 후속 언록 |
| 자식 세션 실행 중 여부            | subagent registry     | `get_run_by_child_session_key` + `is_live_unended_run`   |
| 계획 파일 진행 (체크박스)         | `workspace/sessions/<session_id>/plans/*.md`     | orchestrator가 `- [ ]` → `- [x]` 편집                    |
| 실행 증거                         | `src/data/registry.db` (`evidence_events` table)   | SQLite `EvidenceLedger`(공유, WAL, 보존/정리)             |
| 활성 작업 상태                    | `src/data/boulder.json`   | 계획 활성화/복원                                         |

### 연결 (단일 진실 소스)

todo는 TaskFlow를 가리키는 두 개의 선택적 필드를 가질 수 있습니다:

- `flow_id`: 연결된 TaskFlow flow id.
- `step_id`: 연결된 TaskFlow step id (예: `step-2`), 해당 step의 DAG 상태를 재읽기 위해.

**비미러링 원칙**: todo 레이어는 `depends_on`을 복사하지 않고, 웨이브를 저장하지 않으며, step 상태를 캐시하지 않습니다. DAG 상태가 필요할 때 읽기 전용 `taskflow_inspect(action="summary", flow_id)`를 호출하여 `blocked/ready/dispatched/done`을 UI/프롬프트에 매핑합니다.

---

## 설계 철학 및 핵심 원칙

HTN(계층적 태스크 네트워크) 패러다임 채택: 계획 파일 → 체크박스 → 원자 서브태스크 → subagent worker 위임 → 대항적 검증.

```
Plan (workspace/sessions/<session_id>/plans/*.md)
  └─ Wave 0: [Checkbox A] [Checkbox B]          ← 병렬, 의존성 없음
  └─ Wave 1: [Checkbox C] (depends on A, B)      ← Wave 0 완료 대기
  └─ Wave 2: [Final Verification Wave]            ← 전역 마무리

각 Checkbox → 원자 서브태스크로 분해 → subagent worker에 위임
  └─ Worker가 DoneClaim 반환
       └─ AdversarialVerify (독립 검증)
            └─ FullyDone → 체크박스 완료 표시
```

여기서 "웨이브"는 **계획 파일 내의 서술 단위**이며, todolist의 스케줄링 데이터 구조가 아닙니다. "다음 단계를 언제 디스패치할 수 있는가"는 TaskFlow의 `depends_on` + `blocked/ready` 상태로 결정됩니다.

**역사적 원칙**(`ulw-execute` 스킬, 2026-12-02에 `todolist` / `taskflow` 스킬과 함께 은퇴): YOU ARE AN ORCHESTRATOR — NEVER THE IMPLEMENTER. 코드를 작성하지 않고, 프로덕트 파일을 편집하지 않으며, 모든 구현 단위를 서브에이전트에 위임합니다. 현재 스티어링은 이를 강제하지 않습니다: 작고 명확한 변경은 메인 에이전트가 직접 구현할 수 있고, 더 빠르거나 안전할 때 위임합니다(`agent/middlewares/task_intent/core.py`). 운영 계약은 도구 schema와 `todo`의 fan-out 리마인더가 담당합니다.

모델의 자각에 의존하지 않고, 7층 강제로 폐루프를 형성합니다:

```
Before (message arrives)    During                     After
┌──────────┐  ┌────────────────────┐  ┌──────────────────────┐
│ E7 Intent │  │ E6 Delegation ★    │  │ E3 Continuation ★★  │
│ Recognizer│  │ #a fan-out         │  │ idle + incomplete    │
│ ★★       │  │ #b category route  │  │ todo + backoff +     │
│ before_   │  │ #c delegation cmd  │  │ stagnation + abort   │
│ model     │  │ #d barrier         │  │ + recovery mode      │
│ inject    │  └────────────────────┘  └──────────────────────┘
└──────────┘  ┌────────────────────┐  ┌──────────────────────┐
┌──────────┐  │ E1 System prompt   │  │ E5 completion verify │
│ E2 Tool  │  │ orchestrator       │  │ DoneClaim →          │
│ desc      │  │ doctrine           │  │ AdversarialVerify →  │
│ MANDATORY │  │ + hook notice      │  │ FullyDone             │
│ format    │  └────────────────────┘  └──────────────────────┘
└──────────┘                            ┌──────────────────────┐
                                          │ E4 Transition barrier│
                                          │ TaskFlow step status+│
                                          │ subagent alive → block│
                                          └──────────────────────┘
```

---

## 아키텍처 개요

```
Layer 9  │ UI 컴포넌트     │ ProgressFloat.vue (PrimeVue), TaskFlow flow별 그룹화
Layer 8  │ 프론트엔드 상태  │ useTodoList.ts (모듈 레벨 싱글톤) + flow별 그룹화
Layer 7  │ 실시간 통신      │ WS: todo_updated 푸시 + todo_refresh 재연결 시 재전송
Layer 6  │ 압축 보호 ★     │ build_system_prompt가 현재 todos + boulder 상태 주입
Layer 5  │ DAG 실행 ★      │ TaskFlow 제공: depends_on + blocked/ready/dispatched/done (본 레이어 미구현)
Layer 4  │ 오케스트레이션 ★ │ plan → todos → taskflow 디스패치 / sessions_spawn → verify     
Layer 3  │ 도구            │ todo + todo (DAG는 taskflow_* 도구 패밀리가 실행)
Layer 2  │ 서비스           │ TodoService(EvidenceLedger는 `pub_base/`로 이동해 공유, DAG 상태 쿼리는 TaskFlow에 위임)
Layer 1  │ 데이터 저장      │ registry.db (WAL, todos + evidence tables) + boulder.json + plans/*.md
─────────│────────────────│
E1       │ 시스템 프롬프트  │ AGENTS.md: MANDATORY orchestrator doctrine
E2       │ 도구 설명        │ todo docstring 형식 규칙
E3       │ 계속 강제 ★★    │ after_agent 미들웨어: idle+미완료→자동 계속 (백오프/정체/abort/복구)
E4       │ 전환 배리어 ★   │ TaskFlow step 미 done / subagent 실행 중 → completed 블록
E5       │ Completion Verify│ 교리 전용: DoneClaim → AdversarialVerify → FullyDone(런타임 게이트 = 증거 drain)
E6       │ 위임 라우팅 ★    │ #a fan-out + #b category 라우팅 + #c 위임 명령 + #d 배리어
E7       │ 의도 인식 ★★    │ before_model: arming(계획 없음+태스크 의도→주입) + plan-active(계획 있음→reminder)
```

**Layer 5의 DAG 기능은 본 레이어에서 구현되지 않습니다** — TaskFlow(`agent/tools/taskflow/tools/*`)가 제공합니다. 본 레이어는 호출만 하고, 재구축하지 않습니다.

---

## 서비스 레이어

### TodoService

```python
class TodoService:
    @staticmethod
    async def update_todos(session_id: str, todos: list[dict]) -> list[dict]:
        validated = _validate_todos(todos)
        # E4: 전환 배리어 — TaskFlow step 미 done / subagent 실행 중이면 completed 블록
        for todo in validated:
            if todo["status"] == "completed":
                _assert_transition_allowed(todo)
        await store.replace_all(session_id, validated)
        latest = await store.get_todos(session_id)
        await _push_todo_update(session_id, latest)
        return latest

    @staticmethod
    async def get_flow_progress(session_id: str, flow_id: str) -> dict:
        """TaskFlow의 DAG 상태를 todo 뷰에 매핑 (frontier 재계산 없음).
        DAG 스케줄링은 TaskFlow가 소유; 이 메서드는 읽기 전용 taskflow_summary만 호출."""
        from agent.tools.taskflow.tools.taskflow_summary import taskflow_summary
        linked = await store.get_todos_by_flow(session_id, flow_id)
        summary_text = await taskflow_summary.ainvoke({"flow_id": flow_id, "session_id": session_id})
        return {"todos": linked, "summary": summary_text}
```

### EvidenceLedger

`agent/tools/pub_base/evidence_ledger.py`는 검증 감사 트레일을 지탱하는 SQLite 스토어(`src/data/registry.db` (`evidence_events` table), WAL)입니다: `append` + `read_all`이 저장 계약의 전부이며, 호출자 관점에서 행은 불변이고 보존 기간이 오래된 행을 삭제합니다. 세션 범위 뷰는 같은 공유 DB를 읽습니다. `todolist/`에서 `pub_base/`로 이동했고 todolist, TaskFlow, terminal, 파일 도구가 공유하므로 더 이상 todolist 전용 계층이 아닙니다. 클래스 API·프로듀서·행 스키마·파생 스테일 규칙·요약을 소비하는 게이트는 [증거 원장](../gates/evidence-ledger/README.ko.md)에 정리되어 있습니다.

### WS 푸시

```python
async def _push_todo_update(session_id: str, todos: list[dict]) -> None:
    _sync_intent_anchor(session_id, todos)   # plan ended -> clear the anchor
    try:
        await broadcast_to_session(session_id, {
            "event": "todo_updated", "session_id": session_id,
            "content": {"todos": todos}
        }, ensure_ascii=False)
    except Exception as e:
        logger.warning("Failed to push todo_updated for session {}: {}", session_id, e)
```

`_push_todo_update`는 **모든** todo 쓰기(update/add/patch/remove/complete/cancel/reattach)의 유일한 수렴 지점이며, 이제 **앵커 라이프사이클**도 담당합니다. 목록이 비거나 모든 todo가 종료 상태(`completed`/`cancelled`)가 되면 `_sync_intent_anchor`가 `StateKey.PLAN_INTENT_ANCHOR`를 삭제하여 완료된 계획의 의도가 다음 작업으로 새지 않게 합니다. verify todo를 포함해 todo가 하나라도 활성 상태이면 앵커는 유지됩니다. verify 드리프트 게이트 `plan_drifted`([E4](enforcement/README.md#e4-transition-barrier--dual-insurance) 참조)는 이 쓰기 **전에** 실행되므로 정리가 게이트를 해제하지 않습니다.

---

## 도구 레이어

### todo — 전량 교체 또는 로컬 변경

각 todo는 안정적인 `todo_id`를 가지며 system reminder와 읽기 결과 JSON에서 `#N`으로 표시됩니다. `position`은 표시 순서만 결정하고, 로컬 action은 `todo_id`로 대상을 지정하므로 삽입해도 id가 흔들리지 않습니다.

- `replace`(기본): 완전한 `todos` 목록을 전달합니다. 모든 행에 새 `todo_id`가 부여됩니다.
- `patch`: `todo_id` + `content` / `status` / `priority` / `category` 중 임의 항목. `flow_id` / `step_id` / `plan_ref`는 유지됩니다.
- `add`: `content`. `after_todo_id`를 생략하면 끝에 추가하고, `#N`을 주면 해당 todo 바로 뒤에 삽입합니다.
- `remove`: `todo_id`.
- `reattach`: `todo_id` + `flow_id`. 기존 todo를 고아 flow의 GC root로 다시 바인딩합니다.
- `list_orphans`: 활성 todo root가 없는 활성 flow를 나열합니다.

도구는 갱신된 행/목록을 JSON으로 반환하고 `todo_updated`를 push합니다. 없는 id는 현재 유효 목록(`#N` 포함)을 반환하므로 모델이 즉시 재시도할 수 있습니다.

### todo — 명시적 읽기

```python
@tool("todo")
async def todo(session_id: Annotated[str, InjectedState("session_id")] = "") -> str:
    """Read the current todo list from database. Use when unsure of current state."""
    todos = await service.get_todos(session_id)
    return json.dumps(todos, ensure_ascii=False, indent=2) if todos else "No todos found."
```

### 도구 등록 (E2 주입 지점)

```python
def build_todolist_tools() -> list[BaseTool]:
    for t in _TODOLIST_TOOLS:
        t.handle_tool_error = True
        t.metadata = {"scope": "both"}
        if t.name == "todo":
            # add/remove are not repeat-safe; the other actions are.
            t.metadata["idempotent_actions"] = (
                "replace", "patch", "reattach", "list_orphans", "read",
            )
    todo.description += _TODOWRITE_FORMAT_RULES  # E2 형식 규칙
    return list(_TODOLIST_TOOLS)
```

`build_todolist_tools()`에서 todo 설명을 오버라이드하고 MANDATORY 형식 규칙을 주입:

- 각 todo 제목은 WHERE/WHY/HOW/RESULT를 인코딩
- 원자 입자도 (1-3 도구 호출로 완료)
- 동시에 하나의 in_progress만
- subagent 반환 전 completed 마크 금지
- 로컬 action(patch/add/remove)을 우선하고 replace는 전체 재작성 시에만 사용.

### SKILL.md

todolist를 언제 사용할지 (3+ 단계 복잡 작업), 사용 가능 도구, 상태/우선순위/위임 필드, DAG 필드 (TaskFlow에 위임), 규칙(로컬 action 우선, 전체 재작성일 때만 replace, 동시에 하나의 in_progress, subagent 반환 전 completed 마크 금지)을 정의합니다.

### knowledge — 폐기됨(레거시 계획 아이덴티티 저장소)

`knowledge` 도구(`agent/tools/todolist/knowledge/`)는 계획 이름이 아니라 **계획 아이덴티티**를 키로 사용합니다. 연결은 세 가지 소스(`ownership.association_plan_refs()`)에서 옵니다: 세션의 `plan_ref` 상태 키, 세션 todo의 `plan_ref`(SQL에서 `session_id`로 필터), `src/data/boulder.json`에서 `plan_name`이 일치하고 `session_ids`에 해당 세션을 포함하는 work. `identity.resolve_plan_identity()`가 그 이름을 정규화된 계획 경로로 해석하고 저장 디렉터리 `workspace/knowledge/plans/<plan_key>/`를 도출합니다(`plan_key = sha1(리포지토리 루트 상대 계획 경로)[:12]`). 각 디렉터리의 `meta.json`에 가독 `plan_name` / `plan_ref`를 기록합니다. 결과:

- 계획 파일이 다른 같은 이름 계획은 **물리적으로 격리**됩니다 — 각자 자신의 key 디렉터리에 기록하며 서로 덮어쓰지 않습니다;
- boulder `session_ids`로 **하나의 계획 파일**을 공유하는 모든 세션은 같은 경로로 해석되므로 **다중 세션 협업이 유지**됩니다(하나의 디렉터리 공유);
- 계획 파일이 해석되지 않는 세션은 폴백 아이덴티티 `session-<sha1(session_id)[:8]>`에 기록합니다 — 전체 id 해시로 앞 8자가 같은 세션 id도 서로 격리됩니다;
- 이름이 여러 경로에 걸리면 세션 자신의 `plan_ref`를 우선하며, 그래도 모호하면(자기 세션의 폴백 이름이 아닌 경우) 진단 가능한 오류로 거부하고 다른 곳에 조용히 기록하지 않습니다.

`list`는 연결된 계획만(가독 이름 + key) 반환하고, `read` / `write`의 다른 세션·모호한 계획 접근은 거부됩니다(조용한 빈 결과가 아님). 레거시 이름 키 디렉터리 `workspace/knowledge/plans/<plan-name>/`는 key 디렉터리가 생기기 전까지 읽기 가능하며, 쓰기는 항상 key 디렉터리에 기록됩니다. `clear_session`은 세션 전용 아이덴티티 디렉터리를 삭제하고 boulder `session_ids`로 다른 세션과 공유된 계획은 유지합니다; 레거시 디렉터리는 절대 삭제하지 않습니다. boulder 파일 누락/손상, 빈 `session_id`, 알 수 없는 계획은 모두 안전하게 거부됩니다 — 예외도, 교차 세션 읽기도 없습니다.

역사적 구현은 `KnowledgeStore`와 `plan_key = sha1(repo-relative plan path)[:12]`를 사용합니다.

---

## 오케스트레이션 실행 레이어

### 5단계 흐름

```
Phase 1: 계획 선택 → src/data/boulder.json 읽기, workspace/sessions/<session_id>/plans/*.md 리스트, 매치 또는 복원
Phase 2: Boulder 상태 생성/업데이트 → boulder.json 작성, 단계/태스크를 todos로 등록
Phase 3: 다음 체크박스 실행 (스케줄링은 모두 TaskFlow에 위임)
  → 첫 번째 미체크 체크박스 찾기
  → 원자 서브태스크로 분해
  → taskflow(action="run_task", flow_id, task, depends_on=[...])로 등록
  → blocked는 디스패치 안 함; ready는 taskflow(action="dispatch")로 일괄 디스패치
  → taskflow(action="wait_all")로 전체 flow 완료 또는 중단 대기(자동 resume이 결과 주입과 후속 언록 수행)
  → DELEGATE EVERYTHING via delegation router (E6)
Phase 4: 검증 및 증거 기록 → 5 gates → `src/data/registry.db` (`evidence_events` table)
Phase 5: 진행 마크 → 체크박스 - [ ] → - [x], 계속할지 묻지 않음
```

### 계획 → TaskFlow 매핑

1. `taskflow(action="create", flow_id, description, initial_state)` — flow 생성.
2. `taskflow(action="run_task", flow_id, task, depends_on=[...])` — step 등록: 의존성 없음 → `dispatched`; 의존성 미충족 → `blocked` (디스패치 안 함); 알 수 없는 의존성 id → 에러, 상태 변경 없음.
3. `taskflow(action="resume", flow_id, child_session_key, result)` — 결과 주입: step이 `done`이 되고, `blocked` 의존성이 `ready`로 언록. `auto_dispatch=True`(기본값)는 ready 집합 전체를 즉시 디스패치합니다. `auto_dispatch=False`면 언락만 합니다.
4. `taskflow(action="dispatch", flow_id, step_ids)` — ready step의 명시적 재시도 디스패치(일반 ready는 자동 디스패치됩니다).
5. `taskflow(action="wait_all", flow_id, timeout, poll_interval)` — 전체 flow 완료 또는 중단 대기(자동 디스패치 wave 추적).
6. `taskflow(action="finish", flow_id, summary)` — 마무리; `taskflow_inspect(action="summary")`로 언제든 재읽기 가능.

### step 상태 기계 (TaskFlow 권위 정의)

```
blocked (의존성이 모두 done이 아님; run_task는 등록만, spawn 없음)
  → ready (의존성 충족, 디스패치 대기; taskflow(action="resume")이 언록)
  → dispatched (detached 자식 세션 spawn, child_session_key 영속화)
  → done (taskflow(action="resume")으로 결과 주입 완료)
```

### HTN → TaskFlow 기능 매핑

| 계획 레이어 개념 (HTN)    | TaskFlow 기능                                                             |
| ------------------------- | ------------------------------------------------------------------------- |
| 체크박스 간 의존성        | step의 `depends_on` (step-id 리스트)                                      |
| 웨이브                    | 명시적 웨이브 없음; `ready` 상태 = "현재 웨이브"                          |
| 노드 상태                 | `status ∈ {blocked, ready, dispatched, done}` (`state_json` 내)           |
| Frontier (실행 가능 항목) | `ready` 상태; plan/resume/replan/update_steps 후 자동 디스패치, 수동 dispatch는 `deps_satisfied` 검증 |
| 의존성 미충족 시 블록     | `taskflow(action="run_task", ..., depends_on=[...])`가 `blocked`로 등록, spawn 없음 |
| 완료 시 후속 언록         | `taskflow(action="resume")`이 step을 `done`으로 + `unlock_dependents`               |
| 병렬 디스패치             | plan/resume/replan/update_steps가 ready wave를 자동 디스패치(`taskflow(action="dispatch")`는 재시도·명시적 보류용) |
| 병렬 자식 세션 대기       | `taskflow(action="wait_all", ...)` 전체 flow 유계 대기                             |
| DAG 상태 재읽기           | `taskflow_inspect(action="summary", flow_id)`로 각 step의 status/depends_on + 카운트 표시   |

### 병렬 딜리버리 채널 결정

| 토폴로지                     | 조건                           | 전략                                        |
| ---------------------------- | ------------------------------ | ------------------------------------------- |
| 독립 채널 → 병렬 workers     | 분리 파일, 공유 계약 없음      | 일괄 병렬 spawn burst (자동 디스패치되는 ready wave) |
| 순서 의존 채널 → 웨이브 직렬 | C가 A와 B 완료 필요            | 선행 step `done` 후 `depends_on` + `resume` 언록으로 실행 |
| 중복 채널 → team             | 동일 모듈/계약, 병렬이 더 빠름 | 직렬화 또는 수동 조정                       |

---

## 압축 보호 레이어

현재 todos + boulder 상태는 캐시된 system prompt에 박히지 않고 `DynamicReminderMiddleware`가 매 턴 `todo_block` / `boulder` system-reminder로 주입합니다. 압축 시 live 스냅샷을 기록하고 reminder catalog 해시 상태를 리셋하므로, 다음 턴은 오래된 블록을 재생하지 않고 SQLite에서 다시 앵커링합니다.

### 주입 내용

| Block                      | 데이터 소스       | 컨텍스트 비용 | 설명                                              |
| -------------------------- | ----------------- | ------------- | ------------------------------------------------- |
| `_build_todo_block()`      | registry.db + `StateKey.PLAN_INTENT_ANCHOR` | ~10행 | 인텐트 앵커(승인된 경우) + 현재 todo 리스트 + 상태 + TaskFlow flow/step 연결 |
| `_build_boulder_block()`   | src/data/boulder.json | ~5행          | 활성 작업 상태                                    |
| `_build_knowledge_block()` (retired) | workspace/knowledge/plans/&lt;plan_key&gt;/ | — | Model-facing knowledge block is no longer injected |

### 구현

```python
def _build_todo_block(session_id: str) -> str:
    todos = _read_todos_sync(session_id)
    if not todos:
        return ""
    # The approved plan's INTENT rides with the working plan; guarded so a
    # broken anchor can never drop the todo list itself.
    anchor_text = ""
    try:
        anchor = read_intent_anchor(session_id)   # workspace.intent_anchor_view
        if anchor:
            anchor_text = format_intent_anchor(anchor)
    except Exception as error:
        logger.debug("prompt builder: intent anchor read failed ({})", error)
    lines = ["## Current Todo List"]
    if anchor_text:
        lines.append(anchor_text)                  # Goal / Must-have / Must-NOT-have / Accept
        lines.append("")
    for todo in todos:
        icon = _TODO_ICONS.get(todo.get("status", ""), "○")
        tag_parts = [todo.get("category") or "quick"]
        delegation = todo.get("delegation")
        if delegation and delegation != "self":
            tag_parts.append(delegation)
        if todo.get("flow_id"):
            tag_parts.append(f"flow:{todo['flow_id']}")
        if todo.get("step_id"):
            tag_parts.append(todo["step_id"])
        tag = f"({', '.join(tag_parts)})"
        todo_id = todo.get("todo_id")
        id_prefix = f"#{todo_id} " if todo_id else ""
        lines.append(f"- [{icon}] {id_prefix}{tag} {todo['content']} ({todo.get('priority') or 'medium'})")
        notes = str(todo.get("notes") or "").strip()
        if notes:
            lines.append(f"  notes: {notes[:300]}")
    lines.append(
        "Your todo list is tracked by the continuation system. "
        "Incomplete todos will trigger automatic continuation."
    )
    lines.append(
        "Completion is verified by the completion verification contract — unverified claims will be rejected."
    )
    return "\n".join(lines)
```

인텐트 앵커는 **하나의 블록**으로 렌더링되며(블록 전체 해시 중복 제거, todo 단위 아님), 시스템 프롬프트에 없어(프리픽스 캐시 안전) 압축 후 다시 주입됩니다(reminder catalog의 해시 상태가 초기화되기 때문). 이를 검사하는 verify 게이트는 [E4](enforcement/README.md#e4-transition-barrier--dual-insurance), 플랜 모드 측은 [플랜 모드 §인텐트 앵커](../../plan-mode/README.ko.md#인텐트-앵커--승인된-계획의-파일이-아닌-의도를-보관)를 참조하세요.

### omo의 5층 방어보다 경량인 이유

| omo의 5층                     | 본 접근 방식                                       |
| ----------------------------- | -------------------------------------------------- |
| Prune 보호 리스트             | 불필요 (todos가 시스템 프롬프트 내)                |
| 압축 전 스냅샷 + 압축 후 복원 | reminder catalog가 담당 (`build_reminder_snapshot` + `reset_session`), system prompt 아님 |
| 8세그먼트 압축 컨텍스트 주입  | 불필요 (todos가 대화 기록에 없음)                  |
| 60s 압축 보호 창              | 불필요 (보호할 계속 주입기 없음)                   |
| 계속 강제기                   | 필요, after_agent 미들웨어로 간소화 (E3)           |
| 지식 요약 주입                | 신규 `_build_knowledge_block()` (약 25행)          |
| **합계 ~600+ 행**             | **~65행 (프롬프트 주입) + ~130행 (계속 미들웨어)** |

---

## 프론트엔드

### 프론트엔드 상태 레이어 (useTodoList.ts)

모듈 레벨 싱글톤, WebSocket 구동, TaskFlow flow별 그룹화:

```typescript
interface Todo {
  content: string;
  status: "pending" | "in_progress" | "completed" | "cancelled";
  priority: "high" | "medium" | "low";
  category?: "quick" | "deep" | "ultrabrain" | "visual" | "git" | "writing";
  delegation?: "self" | "subagent";
  flow_id?: string | null;
  step_id?: string | null;
  taskflow_status?: "blocked" | "ready" | "dispatched" | "done" | null;
}
```

WS 이벤트: `todo_updated` (변경 시 푸시) + `todo_refresh` (재연결 시 재전송).

### UI 컴포넌트 (ProgressFloat.vue)

- **ProgressFloat.vue**: 채팅의 계획 플로트 — `flow_id`별로 그룹화한 TODO와 TaskFlow 플랫 단계 목록, 기본값은 알약 형태로 접힘. 펼친 헤더에서 **작업 보드**(`TaskFlowBoardPanel.vue`, 세션 단위 오른쪽 사이드바 탭)를 열면 각 흐름의 단계가 상태별 레인으로 배치됩니다. UI에서 계획을 보여 주는 두 번째 면은 이것뿐입니다(입력창 위 dock은 설계에 따라 제거됨).

### WS 메시지 형식

```json
{
  "event": "todo_updated",
  "session_id": "xxx",
  "content": {
    "todos": [
      {
        "content": "Implement login",
        "status": "completed",
        "priority": "high",
        "flow_id": "login-flow",
        "step_id": "step-1",
        "taskflow_status": "done"
      }
    ]
  }
}
```

`taskflow_status`는 `taskflow_inspect(action="summary", flow_id)`로 재읽기한 step 상태이며, 프론트엔드는 웨이브/의존성을 재계산하지 않습니다.
