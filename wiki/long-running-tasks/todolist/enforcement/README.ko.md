# 🛡️ TodoList 강제 레이어 — E1–E7와 오케스트레이터 규율

[English](README.md) · [中文](README.zh.md) · **한국어** · [日本語](README.ja.md)

> [TodoList](../README.ko.md)의 일부: 오케스트레이터가 계획하고 위임하고 검증하며 정직하도록 유지하는 일곱 개의 강제 레이어(E1–E7).

---

## 강제 레이어 E1–E7

### E1: 시스템 프롬프트 강제 — orchestrator doctrine

`AGENTS.md`에 추가. 제로 코드, 순 텍스트:

```markdown
## Task Management & Orchestration (CRITICAL)

### Orchestrator Doctrine (MANDATORY)

YOU ARE AN ORCHESTRATOR — NEVER THE IMPLEMENTER.

- You DO NOT write code. You DO NOT edit product files.
- EVERY unit of implementation MUST be delegated to a spawned subagent.

### When to Create Todos (MANDATORY)

- Multi-step task (2+ steps) → ALWAYS create todos first
- Uncertain scope → ALWAYS (todos clarify thinking)

### Workflow (NON-NEGOTIABLE)

1. IMMEDIATELY on receiving request: todo to plan atomic steps.
2. For each checkbox: decompose into atomic sub-tasks for ONE worker.
3. DELEGATE every sub-task via task tool — route by category.
4. Before starting each step: Mark in_progress (only ONE at a time)
5. After subagent returns: verify via acceptance criteria, then mark completed.

### Transition Barrier (CRITICAL)

- Do NOT mark a todo as completed while its subagent is still running
- Do NOT mark a TaskFlow-linked todo completed while its step is not `done`

### Completion Verification Contract

- DoneClaim → AdversarialVerify → FullyDone
- If verification fails, the task is NOT done — re-dispatch or fix.

**FAILURE TO FOLLOW ORCHESTRATOR DOCTRINE = INCOMPLETE WORK.**
```

### E2: 도구 설명 강제 — 형식 + 위임 규칙

`build_todolist_tools()`에서 todo 설명을 오버라이드하고 MANDATORY 형식 규칙을 주입: 제목에 WHERE/WHY/HOW/RESULT 인코딩, 원자 입자도, 동시에 하나의 in_progress만, subagent 반환 전 completed 마크 금지. 로컬 action(patch/add/remove)을 우선하고 replace는 전체 재작성 시에만 사용.

### E3: 계속 강제기 — 사후 클로저 코어 ★★

turn 종료 후 미완료 todo가 있으면 시스템이 자동으로 계속 메시지를 주입하여 LLM을 끌어옵니다. 모델의 자각에 의존하지 않습니다.

**주요 상수**: `_MAX_STAGNATION = 3` (연속 3회 변화 없음 → 정지), `_BASE_COOLDOWN_S = 2.0` (기본 백오프), `_MAX_COOLDOWN_S = 60.0` (최대 백오프), `_FAILURE_RESET_WINDOW_S = 300` (5분간 실패 없음 → 리셋), `_MAX_RECOVERY_ATTEMPTS = 2` (복구 모드 상한), `_MAX_CONTINUATION_TURNS = TODOLIST_INFRA["max_continuation_turns"]` (15) — 연속 계속 turn 상한 → 마지막 정지 지시를 한 번 주입한 뒤 침묵.

**워크플로우**:

```
turn ends (no tool_call, agent loop exits)
  → Summarization.aafter_agent (reset reminder hashes; live todo block rebuilt next turn)
  → TodoContinuationEnforcer.aafter_agent
      → is_abort_error? → skip
      → a turn the gate did not inject (user message / subagent completion)?
        → reset the continuation budget
      → incomplete plan? → no → reset() (+ the skill-review fork)
      → budget spent (latched)? → silent, wait for a user message
      → continuation turns >= 15? → STOP_PROMPT + latch → return
      → get_todos_sync(session_id) → filter incomplete
      → check_stagnation: snapshot compare, N consecutive no-change?
          → should_enter_recovery? → RECOVERY_PROMPT
          → else: stop continuation
      → is_in_cooldown? → skip
      → build continuation prompt (full todo status + flow/step)
      → maybe_trigger_auto_turn(session_key, prompt)
          → detect_state()
              → idle? → fire-and-forget
              → busy(ws_task/answering)? → the ENDING TURN's own stream is still
                draining (this hook runs inside it): wait up to
                TODOLIST_INFRA["continuation_self_idle_wait_s"] (30 s) for it to
                finish, then fire
              → busy(hitl_pending/auto_turn_inflight)? → refused, dropped
                (a continuation fired from inside an auto-turn instead chains
                 behind that in-flight task via _AUTO_TURN_CTX)
      → user message inside that wait → still busy at the cap → drop → reset()
```

**계속 예산**: `mark_injected` — 모든 지시가 trigger에 수락된 뒤 반드시 지나는 유일한 지점 — 은 그 turn도 세므로, 이 카운터는 실제로 전달된 연속 계속 turn 수 그 자체입니다 (trigger가 거부한 지시는 세지 않고 다음 turn 종료 때 재시도합니다. 복구 지시도 함께 셉니다). 15에 도달하면 강제기는 마지막 `[SYSTEM DIRECTIVE: CONTINUATION BUDGET EXHAUSTED]` 지시를 보내고 세션을 래치한 뒤, 이 강제기가 스스로 주입하지 않은 turn — 실제 사용자 메시지, 또는 subagent 완료 알림 (새 이벤트이지 계속이 아님) — 이 카운터와 래치를 리셋할 때까지 침묵합니다. 이 상한은 정체 감지가 볼 수 없는 형태(모델이 매번 계획을 조금씩 수정해 — 상태 하나를 바꾸고 step 하나를 추가해 — 스냅샷을 계속 움직여 streak이 발화하지 않는 경우)를 커버합니다. 실행 중인 auto-turn 안에서 발화한 계속은 `already_pending`을 반환하는 대신 `_AUTO_TURN_CTX`로 그 진행 중 태스크 뒤에 체인되어, 마무리 지시가 유실되지 않습니다.

**최종 검증 리마인더**: 계획이 완료되었을 때(미완료 todo도, 열린 flow도 없음) 게이트는 계획을 완료로 처리하기 전에 한 번의 자동 turn으로 자체 점검 프롬프트를 보낸다. diff를 다시 읽고 테스트/타입 검사/lint를 실제로 실행하며, 사용자 대상 변경은 실행해 확인한다. 이것은 **게이트가 아니라 프롬프트**이며, 증거를 검사하거나 차단하지 않는다. 스로틀은 완료된 계획의 fingerprint를 키로 사용하므로, 계획을 확장하면 새 리마인더가 발송된다. 전달이 거부되면 재시도한다. TaskFlow 세션은 건너뛴다(flow의 finish 게이트가 검증을 담당한다). 자동 turn 채널이 **없는** 경우(headless 실행, eval 하네스)는 거부가 아니다 — 거기서는 리마인더가 결코 전달될 수 없으므로, 게이트는 완료된 계획을 전달 불가능한 프롬프트 뒤에 방치하지 않고 스킬 추출로 진행한다.

**파일**: `stagnation_tracker.py`(~190줄) + `todo_continuation/core.py`(~545줄) + `agent/core.py`(~2줄 등록).

### E4: 전환 배리어 — 이중 보험

**프롬프트 레벨** (E1 AGENTS.md): subagent 실행 중 / TaskFlow step 미완료 시 completed 마크 금지.

**코드 레벨 하드 블록** (`service.py`), 두 소스 모두 todolist 내에 스케줄러를 구축하지 않음:

1. **TaskFlow step 상태**: todo가 `flow_id`/`step_id`에 연결 → `done`만 `completed` 허용. `blocked`/`ready`/`dispatched`는 모두 블록.
2. **subagent registry liveness**: todo가 `subagent_id`에 연결 → `get_run_by_child_session_key` + `is_live_unended_run`으로 자식 세션 실행 중 판단.

```python
for todo in validated:
    if todo["status"] != "completed":
        continue
    # 소스 1: TaskFlow step 상태
    flow_id, step_id = todo.get("flow_id"), todo.get("step_id")
    if flow_id and step_id:
        step_status = _read_taskflow_status(flow_id, step_id)
        if step_status is not None and step_status != "done":
            raise TodoStoreError(
                f"Cannot mark todo completed: TaskFlow step {step_id} is '{step_status}'. "
                "Call taskflow(action='wait_all') to wait for the whole flow to finish/stop first."
            )
    # 소스 2: subagent liveness
    if todo.get("subagent_id") and _is_subagent_running(todo["subagent_id"]):
        raise TodoStoreError(
            f"Cannot mark todo completed: subagent {todo['subagent_id']} is still running."
        )
```

**verify todo 계약 + 인텐트 드리프트 게이트**(시스템 소유 `[VERIFY]` todo, MAIN 에이전트 전용). 비어 있지 않은 모든 계획에는 꼬리에 verify todo가 하나만 붙습니다. 완료는 모든 work todo 종료, Phase 1 시스템 사실 대조(handoff↔evidence ledger) 통과, 계획 비표류가 조건입니다. 검증은 호출자가 직접 수행하며(reviewer 서브에이전트 없음) `intent_match` / `intent_deviations`를 보고하고 이탈 todo를 근거와 수정 제안과 함께 다시 엽니다. OK가 아닌 결말로 끝난 실행(`budget_exhausted` / `timeout` / `killed` / `error`)은 finished가 아니라 **failed**로 표시됩니다 — 보고서는 부분적이며, 계속 프롬프트가 그렇게 밝히고, 그런 실행 위에서 verify를 완료해도 스킬 추출이 열리지 않습니다(outcome이나 run이 없으면 fail-open).

이 게이트에서 `dirty_paths(...)`가 변경 경로를 보고하면 `_assert_transition_allowed`는
Gate C의 읽기 전용 도구 면으로 유계 `fork_agent(mode="light")`를 추가 실행하며,
예산은 `TODOLIST_INFRA["verify_fork_max_turns"] = 30`회입니다. fork 오류나 불명확한
verdict는 fail-open이고, 명시적 `VERIFY_FAIL`는 `failed_todos`에 지정된 todo만
다시 열며 verify는 pending으로 유지됩니다. 변경이 없으면 호출자의 프롬프트 수준
-self 검증은 그대로입니다.

`_assert_transition_allowed`의 머신 게이트는 verify todo 완료 **전에** `plan_drifted()`를 실행합니다. 계획 파일이 앵커 기록 시점의 리비전으로 해싱되지 않으면 완료를 거부하고 replan을 요구합니다. 앵커 자체는 매 턴 todo 리마인더에 실리고(시스템 프롬프트에는 없음), todo 목록이 사라지면 `_push_todo_update`가 삭제하므로 오래된 의도가 다음 작업으로 새지 않습니다. [플랜 모드 §인텐트 앵커](../../../plan-mode/README.ko.md#인텐트-앵커--승인된-계획의-파일이-아닌-의도를-보관)를 참조하세요.

### E5: 완료 검증 계약 ★★

3단계 완료 검증으로 "가짜 완료"에 대한 최종 방어선:

런타임 게이트는 `SubagentCompletionDrainMiddleware`이며 `[GATE] Completion blocked: verification evidence missing or failing`을 주입합니다.

```
Worker 반환 → DoneClaim → AdversarialVerify (5 gates) → FullyDone / NOT done
  Gate 1: Plan reread (계획 재읽기, 수락 기준 확인)
  Gate 2: Automated verification (검증 명령 실행)
  Gate 3: Manual QA (인공 또는 agent가 확인)
  Gate 4: Adversarial QA (stale state / dirty worktree / leftover resources 탐지)
  Gate 5: Cleanup (임시 리소스 정리)
```

**구현**: `verifier.py`는 없습니다. 이는 프롬프트상의 교리이며, 런타임 게이트는 `SubagentCompletionDrainMiddleware`(`subagent_completion_drain/core.py` 확장, subagent 완료 후 검증 리마인더 추가)입니다.

### E6: 위임 라우팅 ★

**라이프사이클**:

```
LLM creates todo (with category + delegation fields)
  → #a fan-out reminder (first time per session)
  → #b category tells LLM which subagent type to spawn
  → #c AGENTS.md guides how to delegate
  → Dependent steps: taskflow(action="run_task", depends_on=[...]) → blocked or dispatched
  → Ready steps: taskflow(action="dispatch", flow_id, step_ids) → get child_session_key
  → LLM updates todo's subagent_id + flow_id/step_id
  → #d-prompt: "Do NOT mark done before step done / subagent returned"
  → #d-code: update_todos() checks step status + is_live_unended_run() → hard block
  → taskflow(action="wait_all") waits for the whole flow to stop → auto-resume injects results → E5 completion verification → LLM marks completed
```

**Category 라우팅 테이블**(은퇴한 `ulw-execute` 스킬이 가르치던 것; 같은 라우팅은 이제 `todo`의 `_FANOUT_REMINDER`와 `delegation` 필드 설명이 담당합니다):

| Category     | 라우팅 대상                      | 설명                              |
| ------------ | -------------------------------- | --------------------------------- |
| `quick`      | subagent spawn (default model)   | 기계적, 단일 파일, 보일러플레이트 |
| `deep`       | subagent spawn (reasoning model) | 복잡한 디버깅, 연구 집약형        |
| `ultrabrain` | subagent spawn (최강 model)      | 진정으로 어려운 논리 문제         |
| `visual`     | subagent spawn                   | 프론트엔드, UI/UX                 |
| `git`        | subagent spawn                   | git 작업                          |
| `writing`    | subagent spawn                   | 문서                              |

### E7: 의도 인식 및 가이던스 — 사전 트리거 ★★

듀얼 모드 설계로 "모델이 자발적으로 계획 도구를 호출하지 않음" 문제를 해결:

| 시나리오                    | 모드       | 동작                                      |
| --------------------------- | ---------- | ----------------------------------------- |
| 최초 태스크 요청, 계획 없음 | E7a        | 완전 가이던스 프롬프트 주입               |
| arm 완료 + 신규 태스크 요청 | E7a 경량   | 짧은 리마인더 주입                        |
| 활성 계획 + 사용자 메시지   | E7b        | plan-active reminder 추가                 |
| 활성 계획 + turn 종료       | (E3)       | E7 불간섭                                 |
| 비태스크 (질문/잡담)        | 스킵       | 주입 안 함                                |
| 압축 후 + 신규 태스크       | E7a 재 arm | armed 플래그 클리어, 완전 가이던스 재주입 |

**의도 검출**: 경량 휴리스틱, LLM 호출 없음 (제로 지연, 제로 비용) — 질문 패턴 → 비태스크, 잡담 패턴 → 비태스크, 태스크 키워드 → 태스크, 장문 (>100자) 비질문 → 태스크 가능성.

**루프 방지 설계**: E7b가 E7a보다 우선, E7a는 세션당 1회(`_armed_sessions` Set. 이미 armed면 짧은 리마인더만), E7b는 `before_model`에서만 실행(E3의 `after_agent` 계속은 E7b를 트리거하지 않음), `_is_system_directive()`로 시스템 주입 메시지 필터(E7 주입은 `metadata={"origin":"task_intent","internal":true}`를 가지며, 저장소와 필터가 내부 메시지로 올바르게 식별하여 실제 사용자 요청으로 취급하지 않고 세션 제목이나 사용자 요청 추출에도 들어가지 않습니다), E3는 백오프 냉각 있음, 압축 후 re-arm.

**파일**: `agent/middlewares/task_intent/core.py`(~160줄) + `agent/core.py`(~2줄 등록).
