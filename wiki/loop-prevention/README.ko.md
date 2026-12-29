# 🔁 런어웨이 루프 방지: 가드, 브레이커, 크래시 게이팅

[English](README.md) · [中文](README.zh.md) · **한국어** · [日本語](README.ja.md)

> 상시 가동 에이전트가 스스로 빠져나올 수 없는 상황에 갇히는 것을 막는 방법: 모델·도구 호출에 대한 턴 단위 병리 가드, 백그라운드 서비스에 대한 지수 백오프 브레이커, 서브에이전트 간 신뢰할 수 있는 완료 통지 전달, 부팅 시점의 프로세스 수준 크래시 게이팅, 그리고 모든 것이 실패했을 때의 REST / 수동 탈출구.

런어웨이 루프(runaway loop)란 시스템이 스스로 빠져나올 수 없는 모든 순환을 뜻합니다. 같은 문장을 영원히 반복하는 모델 호출, 똑같이 실패하는 인자로 계속 재시도하는 도구 호출, 허공을 향해 찍히는 하트비트나 cron 작업, 부모에게 영원히 도달하지 못하거나(혹은 두 번 도달하는) 서브에이전트 완료 통지, 그리고 크래시 후 재시작되어 같은 크래시로 떨어지는 프로세스가 그 예입니다. 이 하니스는 무인으로 운영되므로(cron 스케줄, 하트비트 기상, 서브에이전트 스윕, 긴 채팅 턴), 모든 루프는 모델에게 '예쁘게 행동해 달라'는 프롬프트가 아니라 *시스템 자신이* 강제하는 경계를 가져야 합니다.

아래의 모든 가드는 두 가지 설계 규칙을 공유합니다:

1. **성능을 낮추되, 절대 크래시하지 않는다.** 보호 기능은 프로세스를 죽이지 않습니다: 백그라운드 서비스는 *정지*하고, 턴은 *우아하게 끝나며*, 부팅 게이트는 프로세스를 HTTP 전용 모드로 *축소*합니다.
2. **항상 탈출구를 남긴다.** 모든 브레이커에는 문서화된 수동 리셋(REST 엔드포인트, 상태 파일 삭제, 프로세스 재시작)이 있습니다.

**사실상의 기준(source of truth):** `agent/middlewares/tool_guardrails/core.py`, `agent/middlewares/iteration_budget/core.py`, `agent/middlewares/execution_advisor/core.py`, `agent/middlewares/max_tokens_boost/core.py`, `agent/middlewares/output_repetition_guard/core.py`, `agent/wrapper/repetition_guard.py`, `agent/middlewares/heartbeat_staleness/core.py`, `agent/middlewares/heartbeat_staleness/loop_watchdog.py`, `agent/middlewares/subagent_completion_drain/core.py`, `agent/tools/subagent/announce/delivery.py`, `agent/tools/subagent/announce/idempotency.py`, `models/LLMs/provider_repetition_penalty.py`, `config/models_settings.py`, `runtime/process/periodic_backoff.py`, `runtime/process/crash_loop_breaker.py`, `skills/builtin/core/cron/scripts/base.py`, `skills/builtin/core/heartbeat/scripts/base.py`, `agent/tools/subagent/registry/sweeper.py`, `server/__main__.py`, `server/trigger/http/cron.py`, `server/trigger/__init__.py`, `server/trigger/channels/core.py`, `pub/func/message/overflow_clip.py`.

## 🎯 개요와 위협 모델

| 루프 고도 | 모습 | 방어 |
|---|---|---|
| **텍스트 데스 루프** (모델 호출 1회) | 같은 문장 / 같은 문자열이 영원히 스트리밍됨 | 모델 패밀리별 샘플링 페널티 (`frequency_penalty` / `presence_penalty`) → `OutputRepetitionGuard` (워커) + `RepetitionGuardWrapper` (메인 에이전트 스트림) |
| **도구 병리 루프** (턴 1회) | 같은 실패 도구 호출, 핑퐁 쌍, 인자 갱신 | `ToolGuardrails`: 5가지 병리 → WARN → BLOCK → HALT, 복구 모드 포함 |
| **무한 턴** | 모델 호출이 끝나지 않음 | `IterationBudget` (메인 210 / executor 150 / 기타 워커 120, 모델 호출만 — 도구 결과는 무료) |
| **잘림 재시도 나선** | `max_tokens`로 잘린 도구 호출이 쓰레기 인수로 실행 → 오류 → 모델이 재발행하며 반복을 태움 | `MaxTokensBoostMiddleware`: 미들웨어 내 유한 재호출(3회 재시도, 부스트 상한, 예산 +0) |
| **오버플로 재시도 나선** | 과대한 컨텍스트가 거부됨 → 압축 실행 → 압축된 컨텍스트도 여전히 오버플로 → 프로바이더가 다시 오류 | `Summarization`: LLM 없는 오버플로 테일 클립을 먼저, 그다음 기존 라우트, 마지막으로 강제 복구 |
| **멈춘 턴** | 수 분간 진행 없음 (도구 행, 끼인 루프) | `HeartbeatStaleness` 도구 하드 타임아웃 → 오류 ToolMessage + stale kill → `HeartbeatTimeoutError`; loop-liveness watchdog → `os._exit(75)` |
| **백그라운드 서비스 루프** | 하트비트 / 스위퍼 / cron 틱이 영원히 실패 | `PeriodicBackoff` (소진 = 서비스 정지) / cron 강등 → 자동 비활성 |
| **완료 통지 유실 또는 중복** | 서브에이전트는 끝났는데 부모가 통지를 못 받거나 두 번 받음 | 완료 drain (1회만 주입) + announce 재시도 사다리 + 멱등 키 |
| **크래시-재부팅 루프** | 프로세스가 부팅 중 크래시하고, 슈퍼바이저가 같은 크래시로 재시작 | `CrashLoopBreaker` → HTTP 전용 모드 |
| **그 외 전부** | 브레이커가 작업을 비활성화했거나 부팅 게이트가 작동함 | Cron REST `failure-state` / `reset-failures`, 상태 파일 리셋 |

방어는 고도별로 계층화되어 있어, 한 층을 빠져나간 실패는 다음 층에 걸립니다:

1. **턴 수준**: 턴 단위 가드가 하나의 대화 턴을 묶습니다 (텍스트, 도구, 반복, 스테일니스).
2. **복구 간주**: `ToolGuardrails` BLOCK은 HALT로 격상되기 전에 *관리되는 재시도 창*을 한 번 얻습니다.
3. **백그라운드 수준**: 주기적 서비스는 지수적으로 백오프하고 연속 5회 실패 후 *정지*합니다.
4. **프로세스 수준**: 크래시-재부팅 루프는 부팅 브레이커를 작동시켜 최소한의 HTTP 전용 모드로 부팅합니다.
5. **운영**: REST 엔드포인트와 문서화된 수동 리셋.

## ⚙️ 구현과 아키텍처

### 턴 수준: `ToolGuardrails`, 도구 호출 병리 감지

메인 에이전트, 워커 에이전트, 백그라운드 리뷰 서브에이전트에서 활성화됩니다. 모든 도구 호출 기록은 평가*이전에* 턴 단위 상태(`state_register_mem`의 `tool_guardrail_state`)에 추가되므로 임계값은 자기 포함적입니다. '2회 이후'는 현재 호출이 2번째임을 뜻하고, 5번째 동일한 무진전 호출 자체가 np=5에 도달해 차단됩니다. 격상 사다리: ALLOW → WARN (대화 기록에 nudge 추가) → BLOCK (설명 메시지와 함께 호출 거부) → HALT (터미널 메시지와 함께 턴이 우아하게 종료, 반복 예산과 동일한 패턴).

| 병리 | 신호 | WARN 이후 | BLOCK 이후 | hard-stop 모드 |
|---|---|---|---|---|
| 동일 실패 반복 | 같은 도구 + 같은 (해시된) 인자가 계속 실패 | 2 | 5 | 5에서 HALT |
| 동일 도구 실패 폭풍 | 같은 도구가 계속 실패, 인자는 달라도 됨 | 3 | 8 | 8에서 HALT |
| 멱등 무진전 | 동일한 멱등 도구(또는 그룹 도구의 멱등 action)가 그 턴에서 이미 반환한 결과 해시를 반환 | 2 | 5 | 5에서 HALT |
| 핑퐁 | 끊김 없는 A → B → A → B 왕복으로, 연속된 두 호출이 모두 무진전 | 4 | 6 | 6에서 HALT |
| 인자 갱신 | 같은 멱등 도구가 결과가 변하지 않는 인자 변형을 순환 | 3개 변형 | 5개 변형 | 5에서 HALT |
| 시그니처 연속(상태 무관) | 같은 도구 + 같은 인자 해시의 연속 호출. 결과 상태와 무관(terminal은 5) | 3(terminal: 5) | 경고 예산 소진 후 해당 정확한 시그니처 | 턴당 최대 3회 WARN, 이후 그 정확한 호출을 턴이 끝날 때까지 차단. 시그니처가 바뀌면 리셋 |
| 결과 반복(비멱등 도구) | 인자는 계속 바뀌는데 같은 도구가 바이트 단위로 동일한 결과를 연속 반환(`probe1.py`, `probe2.py`…) | 3 | 6 | 6에서 HALT |

네트워크 명령 실패는 이제 도구 오류로 연결됩니다: `curl`/`wget`/`git fetch`/`git clone` 등의 비영 종료는 `ToolException`을 발생시켜 `handle_tool_error`가 `ToolMessage(status="error")`를 만들고 exact-failure 카운터가 인식합니다. 로컬 명령(pytest, 컴파일러, 스크립트)의 비영 종료는 일반 텍스트(`status="success"`)로 반환되어 agent가 실패를 읽고 반복할 수 있습니다. `web(fetch)`의 HTTP 4xx/5xx도 동일하게 raise합니다. 시그니처 연속은 또 다른 사각지대(인자가 같고 성공처럼 보이는 반복)를 잡습니다. `streak_max_warnings_per_turn`회까지 경고하고, 예산을 다 쓰면 그 정확한 도구 + 인자 시그니처를 턴이 끝날 때까지 차단합니다. 따라서 같은 명령을 계속 재실행하는 퇴화 루프가 전체 반복 예산을 소진할 수 없습니다. 차단은 해당 시그니처에만 적용되며(다른 인자와 도구는 계속 사용 가능), 복구 모드를 우회합니다(반복 차단을 일회성 재시도로 풀어서는 안 됩니다).

의도적인 예외가 하나 있습니다. 테스트 파일(경로에 `tests/` 포함, `test_*.py`, `*_test.py`)을 읽는 `read_file`은 인수 검증 피드백이지 무의미한 탐색이 아닙니다. 시그니처 연속을 진행시키지 않고 no-progress/페어 경로에도 들어가지 않으므로, 단언 실패 후 기대값을 다시 읽을 수 있습니다. 예외는 `read_file`뿐이며, terminal/search와 소스 파일 읽기는 정상적으로 계산합니다.

**결과 반복**은 시그니처 탐지가 아직 놓치는 루프를 보완합니다: 호출마다 인자는 바뀌지만 출력은 바이트 단위로 동일한 경우입니다. SWE 20261103_203547의 Sympy 실행이 대표적입니다 — agent는 `probe1.py`부터 `probe19.py`까지 작성해 매번 같은 `prettyForm`을 출력하면서 90회 예산을 모두 쓰고 라이브러리 코드는 건드리지 않았습니다. 탐지기는 비멱등 도구에 대해 '도구별 연속 동일 결과'를 세고(멱등 도구는 기존 no-progress 체인이 담당), `result_repetition_warn_after`에서 도구별로 한 번 경고하며, `result_repetition_block_after`에서 도구 전체를 차단합니다. 시그니처 차단과 마찬가지로 복구 모드를 우회하고 턴이 끝날 때까지 유지됩니다. 다른 도구(쓰기 도구 포함)는 계속 사용할 수 있으므로 agent는 맴돌던 변경을 적용할 수 있습니다.

**성공한 소스 편집은 차단을 해제합니다**: `patch_file`은 자체 metadata에 `clears_guardrail_blocks`를 선언하고, ToolGuardrails는 그 호출이 성공하면 누적된 모든 차단·시그니처·결과 연속 기록과 실패/무진전 카운터 및 호출 기록을 지웁니다. 가드를 작동시킨 프로브는 편집 전 파일이 답한 것이므로, 검증 도구를 계속 차단하면 agent가 새 후보를 테스트할 수 없습니다. 반면 새 `probeN.py`를 만드는 `write_file`은 이 플래그가 없어 자신이 속한 루프를 다시 열 수 없습니다.

중요한 세부 사항:

- **복구 모드** (`recovery_mode_enabled=True` 기본값): 첫 BLOCK은 턴을 벽돌로 만들지 않습니다. 턴은 복구 상태로 들어가고, *precheck* 경로가 차단된 도구를 풀어주어 재시도가 새로 평가됩니다. 이후 BLOCK마다 위반 카운터가 증가하고, 카운터가 `recovery_max_violations`(기본 1)를 초과하면 HALT로 격상됩니다. 요컨대 즉석 벽이 아니라 관리되는 재시도 창입니다. 엄격한 비복구 동작을 원하면 `recovery_mode_enabled=False`로, 모든 BLOCK 임계값을 HALT로 바꾸려면 `hard_stop_enabled=True`로 설정하세요(표 참조).
- **무진행이란 곧 정체(stagnation, `is_stagnant`)**입니다: 성공한 멱등 호출은 **동일 도구**가 그 턴에서 이미 같은 `result_hash`를 반환한 경우에만 무진행으로 판정됩니다. 결과가 바뀌면 진전입니다. 그룹 도구는 전체 플래그 대신 `idempotent_actions`를 선언할 수 있습니다. `action` 인자가 그 허용 목록에 있는 호출만 해시됩니다(TaskFlow는 `create`/`plan`/`update_steps`/`resume`, `knowledge`는 `read`/`list`). 허용 목록은 스칼라 플래그보다 우선하며, 목록에 없거나 누락된 action은 재실행 가능으로 취급되지 않습니다. **핑퐁 쌍**은 인접 호출의 두 도구 이름을 해시하고, *연속된 두* 호출이 모두 정체일 때만 누적됩니다. 에러가 하나라도 있거나, 결과가 변화(비정체)하거나, 성공한 비멱등(변이) 호출이 하나라도 있으면 누적된 모든 쌍 연속 기록이 0으로 돌아갑니다. 멱등 도구의 결과 변화 역시 인자 갱신으로 세지 않으며, 비멱등 도구의 성공은 인자 갱신 상태를 완전히 비웁니다.
- 가드 상태는 엄격히 **턴 범위**입니다: `before_agent`가 리셋하므로 새 턴은 깨끗하게 시작합니다.

### 턴 수준: `IterationBudget`

턴당 **모델 호출**만 1회 1단위로 셉니다. 도구 호출 쌍은 총 1단위입니다——호출을 담은 `AIMessage`를 만든 모델 호출이며, `ToolMessage` 결과는 무료입니다. `HumanMessage` / `SystemMessage` / 주입된 system-reminder 자체는 소모하지 않고, 뒤따르는 모델 호출만 소모합니다. 메인 에이전트는 210, executor 서브에이전트는 150, 그 외 워커 에이전트는 120 (기본값 120; 메인/서브 상한은 각각 210/150 기본값보다 낮게 설정할 수 없음). 소진된 모델 호출은 **모델을 호출하지 않고** 터미널 AIMessage를 반환하므로, 마지막으로 도구를 요청한 AIMessage의 도구 호출과 결과는 끝까지 실행됩니다(쌍을 깨지 않음). 내부 완료 통지 턴은 면제됩니다(반복을 소모하지 않음). 카운터(`iteration_budget` / `iteration_budget_used`)는 일반 턴마다 리셋됩니다. 연속 턴(goal-loop의 `CONTINUE`/`DRIFTED`와 steer)은 `CONTINUATION_TURN`을 설정해 `before_agent`가 누적 카운터와 부스트된 상한을 유지합니다. 원래 상한의 남은 예산이 50% 이하인 연속은 3회 감소 부스트(상한 1.5x: explore 120->180, executor 150->225)를 받지만, 연속된 긴 결과의 유사도가 >80%이면 거부됩니다. 부스트 없이 `used >= cap`이면 `BUDGET_EXHAUSTED`와 `goal_loop_budget_exhausted_no_boost`로 확정됩니다. 기존 `run_iteration_cap` / `run_iteration_used` 키는 제거되었습니다.

### 턴 수준: `ExecutionAdvisorGate`(메인 에이전트 전용)

메인 에이전트에 설치되며 서브에이전트에는 절대 설치되지 않습니다(자식 빌더가 추가하지 않고, `_active`도 `:subagent:`/`:swarm:` 세션을 거부합니다). 한 턴 안의 **읽기/탐색** 도구 호출을 누적해 조언만 하고 차단하지는 않습니다(도구는 `metadata.delegation_pressure`가 `"count"`일 때만 집계되며 `"exclude"`는 제외). **5**회(`plan_nudge_after`)에 **PLANNING NUDGE**를 한 번 내보내며, 실제로 등록된 계획 도구만 언급합니다 — 단순 작업은 `todo`, 다단계 작업은 `taskflow(action="plan")`. 이 턴에서 `todo`도 flow 생성도 없었을 때만 발동합니다. `todo`만 있고 항목 수가 **7**개 이상(`todo_count_escalate_after`)이면 `todo` 반환 시점에 즉시 TaskFlow 전환 힌트를 한 번 주입하며, 추가 읽기를 기다리지 않습니다. 읽기 **7**회에 자체 mid-turn `abefore_model` 경로로 `<system-reminder source="execution_advisor">` 경고를 한 번 주입하고, **12**회에 더 강한 escalated 시스템 리마인더를 주입합니다. 7/12 메시지는 세 가지로 나뉩니다: 이미 dispatch한 TaskFlow는 "`wait_all` / `dispatch`, 직접 읽지 말 것"을 안내하고, todo만 있고 TaskFlow가 없으면 todo를 서브에이전트 DAG로 전환하라고 명시하며 `sessions_spawn`으로 되돌리지 않고, 계획이 전혀 없을 때만 `sessions_spawn`을 제안합니다. TaskFlow 도구를 호출하면 대기 중이던 todo 항목 수 힌트가 지워지고, successful dispatch wave(`taskflow(action="dispatch")`, plan의 auto-dispatch)는 읽기 카운트와 warn/escalate latch도 리셋해 메인 에이전트가 검사/검증한 뒤 다시 작동하게 합니다. 실패한 spawn/dispatch는 리셋하지 않습니다. accepted/pending `sessions_spawn`은 전체 상태를 리셋합니다. 쓰기만으로는 읽기 카운트가 리셋되지 않으며, 턴 안의 모든 그래프 호출은 그 핸드오프 또는 `after_agent`까지 누적됩니다. `after_agent`는 계획 추적 및 todo 항목 수 플래그까지 모두 지우므로 새 턴은 다시 계획을 재촉받습니다. `SHERRY_EVAL_EXECUTION_ADVISOR=1`은 명시적 평가 arm 선택자로 남고, 제품 메인 체인에는 항상 포함됩니다.

### 턴 수준: `MaxTokensBoostMiddleware`, 도구 호출 잘림 복구

메인 에이전트와 워커 에이전트에서 활성화됩니다. 모델 호출이 잘린 상태
(`finish_reason == "length"` / `stop_reason == "max_tokens"`)로 반환되고 **도구 호출을
포함**하면, 도구 호출 JSON은 쓰레기입니다: 실행은 반드시 실패하고, 모델이 재발행하고,
매 라운드마다 `IterationBudget`을 태웁니다 — 턴 가드에는 전혀 보이지 않는 무한 재시도
나선입니다. 이 미들웨어는 미들웨어 계층 안에서 그 나선을 닫습니다:

- 첫 호출은 원래 `max_tokens`로 실행. 잘림 + 도구 호출인 경우
  `max_tokens = base × 2^attempt`(base는 `MAIN_LLM_OUTPUT_MAX_TOKEN`, 기본 8192,
  상한 32768, 최대 3회 재시도)로 `awrap_model_call` 내 handler를 재호출합니다.
- **구조적으로 유한**: handler 호출은 총 최대 4회, 부스트 값은 상한이 있고, 재호출은
  *미들웨어 내부*에서 완결되므로 `IterationBudget`은 **+0** — 예산으로 나선이
  진행되지 않습니다.
- 잘린 중간 결과는 폐기됩니다. agent 루프에는 최종(복구된) 결과만 보이므로 잘린 내용이
  checkpointer에 기록되거나 도구 실행기로 전달되지 않습니다.
- **스트리밍 재호출은 callbacks 제거**: 첫 호출의 잘린 토큰은 이미 전송되었으므로,
  재호출 전에 `request.config["callbacks"]`를 제거해 중복 출력을 방지하고 `finally`에서
  원래 값을 복원합니다(예외 시에도). 스트리밍/비스트리밍 판단은 `StreamTurn.run()`이
  세션별로 설정하는 `is_stream_turn` 플래그를 읽습니다 — 자식 에이전트(ainvoke)는 이
  플래그를 가지지 않으므로 항상 비스트리밍 경로를 통과합니다.
- 텍스트 전용 잘림(도구 호출 없음)은 여기서 다루는 루프 문제가 아닙니다. 서비스 계층이
  유한한 continuation 재스트리밍(최대 4회)으로 담당합니다.

### 턴 수준: 오버플로 복구 체인, 테일 클립 → 기존 라우트 → 강제 압축

컨텍스트 오버플로는 그 자체가 하나의 루프입니다: 프로바이더가 과대한 요청을 거부 → 압축 실행 → 압축된 컨텍스트도 여전히 오버플로 → 프로바이더가 다시 오류. `Summarization`은 세 단계로 이것을 가둡니다 — 그리고 첫 단계는 LLM을 전혀 호출하지 않습니다:

| 단계 | 메커니즘 | LLM 비용 | 실행 시점 |
|---|---|---|---|
| **1. 오버플로 테일 클립 (P1-2)** | `clip_overflow_tail`(`pub/func/message/overflow_clip.py`)이 꼬리에 연속된 `ToolMessage` 배치를 스텁화 | 없음 | 모든 비-`fits` 라우트(T1/T2/T3) 전, 그리고 각 T4/T5 복구 단계 전 |
| **2. 기존 라우트** | `truncate_tool_results_only` / `compact_only` / `compact_then_truncate` | compact 계열 라우트는 보조 LLM 1회 | 클립 단독으로 추정치를 경계선 아래로 되돌리지 못할 때만 |
| **3. 강제 복구 (T4/T5)** | 먼저 클립, 그다음 압축 + 예산 트렁케이션, `MAX_OVERFLOW_RETRIES`(3)까지 재시도 | compact 단계마다 1회 | 프로바이더의 payload-too-large / context-overflow 오류 이후 |

클립은 메시지를 삭제·재정렬·주입하지 않습니다: `ToolMessage.model_copy`로 내용만 바꾸므로 `id` / `tool_call_id` / `name` / `additional_kwargs`가 모두 살아남고 도구 페어링과 영속 워터마크가 그대로 유지됩니다. 불충분한 클립은 폐기되고 기존 라우트가 원본 리스트 그대로에서 실행됩니다.

▶️ 전체 상세: [컨텍스트 거버넌스](../context-governance/README.ko.md)

### 턴 수준: 텍스트 데스 루프, 샘플링 시점 예방 + `OutputRepetitionGuard`

**샘플링 시점 예방** (`models/LLMs/provider_repetition_penalty.py`): 모든 채팅 패밀리는 OpenAI 호환 / Google 프로바이더에 `frequency_penalty` / `presence_penalty` (기본 0.3 / 0.2)를 보내고, Ollama에는 네이티브 `repeat_penalty` (1.1)를 보냅니다. Anthropic, Bedrock, OpenAI 추론 모델 (o 시리즈 / gpt-5, API가 이 파라미터를 거부함), 알 수 없는 게이트웨이에는 아무 필드도 보내지 않습니다. `.models`의 패밀리별 키 (`MAIN_LLM_FREQUENCY_PENALTY` / `_PRESENCE_PENALTY`, 보조 / TaskFlow / 압축 / 추론 모델도 동일)는 전역 `REPETITION_PENALTY`를 값 단위로 덮어씁니다: 비우면 기본값, 설정값은 [-2, 2] 범위의 유한수여야 합니다. 모델 설정 패널은 각 쌍을 숫자 입력으로 렌더링하고 비숫자 키를 거부하며 범위를 벗어난 값을 입력 즉시 클램프합니다. 이는 토큰이 생성되기 *전에* 반복 확률을 낮추고, 아래 가드들은 사후에 반응하므로 두 계층은 상호 보완적입니다.

**교차 호출 감지** (`OutputRepetitionGuard`, 워커 파이프라인의 미들웨어):

- 콘텐츠는 정규화되고(NFKC → 공백 제거 → 구두점 제거) 처음/마지막 500자를 이용한 이중 `head|tail` MD5로 해시되어, 긴 출력의 어느 쪽 끝에서든 반복을 잡아냅니다. 세션당 30개 해시의 롤링 히스토리를 유지합니다.
- 연속 2회 동일 출력에서 WARN (nudge 추가); 3회에서 HALT (터미널 메시지; halt 플래그는 턴 동안 고착). 교차 호출 매칭은 콘텐츠 1자만 필요로 하므로, 연속 호출 사이에서 반복되는 짧은 문장 하나만으로도 유효한 데스 루프 신호입니다.
- 출력별 **내부 감지**: 중복 세그먼트 비율 > 0.6 (구두점/개행으로 분할, 최소 6세그먼트), 문자 연속 실행 ≥ 8, 2-10자의 짧은 구절이 연속 ≥ 5회 반복. 20자 미만 콘텐츠는 오탐 방지를 위해 건너뜁니다. 내부 경고는 라벨당 세션당 최대 1회 발생합니다.
- **추론은 독립적으로 추적**: `reasoning_content` / `reasoning` / `reasoning_text` kwargs와 인라인 `<think>` / `<thinking>` / `<reasoning>` 래퍼는 별도의 히스토리와 warned 플래그를 사용합니다.
- 미들웨어는 정확히 여섯 개의 세션 상태 키(`SESSION_STATE_KEYS`)를 소유하며, 서브에이전트에서 파생된 에이전트가 해체될 때 해제됩니다. 미들웨어 간 상태 누수가 없습니다.

**스트림 계층** (`RepetitionGuardWrapper`, 메인 에이전트 래핑):

- 청크가 클라이언트에 도달하기 *전*, 스트림 도중에 내부 반복을 잘라냅니다: 경고 하나를 주입한 뒤 해당 호출 스트림의 나머지를 억제합니다.
- HALT 쇼트서킷: 턴에 halt가 기록되면 이후 모델 호출은 halt 메시지를 직접 반환합니다.
- **팬텀 스트림 가드** (옵트인, 프로덕션에서 활성화): 새 dict 입력 호출이 진행 중인 런을 대체할 때 갱신 전 모델 텍스트를 버립니다.

### 턴 수준: `HeartbeatStaleness`, 멈춘 턴 와치독

턴당 1분 타이머(`timer_call_register`)를 등록해 `heartbeat_iter` / `heartbeat_tool` 카운터를 마지막 관측값과 비교합니다. 진행이 있으면 스테일 카운터가 리셋됩니다; 유휴 에이전트에서 **7** 사이클(약 7분), 도구 실행 중에는 **20** 사이클(약 20분) 동안 진행이 없으면 killed 플래그가 설정되고, 다음 에이전트 루프 진입 시 `HeartbeatTimeoutError`를 던져 턴을 우아하게 끝냅니다. 메인과 워커 에이전트 모두에 등록되며, 턴 단위 상태는 `before_agent`에서 리셋되고 타이머는 `after_agent`에서 해제됩니다.

**도구 수준 하드 타임아웃.** `awrap_tool_call`은 `skip_heartbeat`가 아닌 도구에 `stale_cycles_in_tool × heartbeat_interval_minutes` 타임아웃을 적용합니다. 만료되면 로그를 남기고 도구 작업을 포기(취소하지 않음)하며 `heartbeat_tool` / `heartbeat_skip` / `heartbeat_killed` / `heartbeat_stale`을 지우고 오류 `ToolMessage`를 반환해 에이전트가 다른 방법을 시도할 수 있게 합니다. `skip_heartbeat` 도구는 이 타임아웃을 우회합니다. 외부 취소(사용자 stop, 서브에이전트 타임아웃/kill, 종료)는 여전히 도구 작업을 취소합니다.

**프로세스 수준 loop-liveness watchdog.** `agent/middlewares/heartbeat_staleness/loop_watchdog.py`는 Robyn startup handler(`server/__main__.py`)에서 시작됩니다: 데몬 스레드가 30초마다 `call_soon_threadsafe`로 메인 이벤트 루프를 프로브하고, 3회 연속 응답이 없으면 종료 코드 75로 하드 종료해 fleet/데스크톱 supervisor가 프로세스를 재시작하게 합니다(독립 개발 프로세스는 그대로 종료됨). async 도구 타임아웃과 하트비트 타이머 자체가 돌 수 없는 루프 정체를 잡습니다.

### 턴 수준: 사용자 중단, 하위 에이전트 전파, 프로세스 트리

- `stop`은 **세션 범위**입니다. 해당 세션의 메인 턴을 취소하고, **사용자 stop 경로에서만** 기존 cascade kill로 그 세션의 killable 하위 에이전트를 종료합니다(`run_id` 기준 task cancel + 영속 KILLED/reconciliation). 다른 세션의 메인/하위 에이전트는 영향을 받지 않습니다. HITL resume / send-now의 기존 의미는 유지됩니다.
- 포그라운드 `terminal` / `python_repl` / PTC는 별도 프로세스 그룹/세션에서 실행됩니다(POSIX `start_new_session`, Windows 새 프로세스 그룹). 취소/타임아웃 시 **그룹**에 SIGTERM → 제한된 대기 → SIGKILL(Windows `taskkill /T /F`)을 보냅니다. `python_repl`의 스레드 내 자식 프로세스도 남지 않습니다.
- 명시적 `terminal(run_in_background=True)` 작업은 stop 시 유지되고, 세션 삭제 시 기록된 pgid 그룹을 종료합니다. shell 내부 `&` / `nohup`은 포그라운드로 취급되어 그룹과 함께 종료됩니다. bwrap/seatbelt는 프로세스 그룹과 백엔드 네임스페이스로 처리하며, `setsid` 탈출은 P2 경계입니다.
- 사용자 stop으로 종료된 하위 에이전트는 `[subagent:... interrupted]`로 통지되며(failed 아님), steering queue에 들어가 다음 턴을 기다립니다. 자동 턴은 시작하지 않습니다. 메인 턴의 `[interrupted]` marker는 그대로입니다.

### 파이프라인 수준: 서브에이전트 완료 drain + announce 재시도

**주입 drain** (`agent/middlewares/subagent_completion_drain/core.py`): 세션의 `SteeringQueue`를 재수화하고 비우는 `before_model` 미들웨어로, 다음 모델 호출 직전에 대기 중인 완료 캐리어를 주입합니다. SQLite 행은 drain 시 `CONSUMED`로 표시되므로 체크포인트 리플레이(HITL 재개)가 같은 완료를 다시 주입할 수 없습니다. 소비된 행은 500개를 넘으면 오래된 것부터 정리됩니다(`PENDING` 행은 건드리지 않음). 이 미들웨어는 완전히 fail-open입니다: 모든 실패는 로그로 남기고 삼켜지며, 부모 턴은 주입 없이 계속됩니다. 이것이 '이미 끝난 자식을 부모가 영원히 기다리는' 루프를 닫습니다.

**완료 병합** (`SUBAGENT_INFRA["completion_coalesce_enabled"]`, 기본 켜짐): 같은 TaskFlow에 아직 `DISPATCHED` 상태인 다른 스텝이 있으면 `delivery.py`는 EventBus dual-path를 건너뛰고 auto-turn도 트리거하지 않으며 완료를 steering queue에만 넣습니다. 플로우의 마지막 완료만 정상 3채널을 타고 메인 에이전트를 한 번 깨우며, 그 `before_model` drain이 대기 중인 캐리어를 한 번의 모델 호출에 모두 주입합니다. 스위퍼는 자식 실행이 TERMINAL이 된 뒤 `TASKFLOW_INFRA["dispatched_orphan_grace_s"]`(300초)를 넘긴 `DISPATCHED` 스텝을 `child_dead_after_grace`로 실패 처리하므로 크래시 후에도 병합이 영원히 막히지 않습니다.

**전달 재시도 + 멱등성** (`agent/tools/subagent/announce/delivery.py`, `idempotency.py`): 바쁜 세션의 완료 통지는 고정 사다리로 일시적 실패를 재시도합니다(5s / 10s / 20s, 최대 `announce_retry_max=3`; 컴팩션 에러는 1s / 2s / 4s / 8s). 영구 실패는 재시도하지 않습니다. 모든 전달은 `subagent_announce:{run_id}:gen:{generation}` 키로 유계 메모리 멱등 집합에 기록되므로, 재시도된 announce가 이중 주입할 수 없습니다. 재시도 소진 → run FAILED; 소프트 재시도 한도 → SUSPENDED; `max_announce_retry_count`(10) 재시도에 도달했거나 24시간 나이 한도를 넘은 run은 폐기됩니다. 스위퍼의 고아 복구와 함께 서브에이전트 라이프사이클의 전달 측면에 경계가 생깁니다.

### 백그라운드 수준: `PeriodicBackoff`, 브레이커 하나, 서비스 셋

`runtime/process/periodic_backoff.py`는 순수 상태 머신입니다(스레드 없음, I/O 없음):

- `record_failure()`: `consecutive_failures += 1`; `current_interval = min(base × factor^n, max_interval)`; `consecutive_failures >= max_consecutive_failures`일 때 소진.
- `record_success()`: 완전 리셋. 기본값: `factor=2.0`, `max_interval=7200s`, `max_consecutive_failures=5`.

| 서비스 | 기본 간격 | 실패 간격 | 소진 시 |
|---|---|---|---|
| 하트비트 (`skills/builtin/core/heartbeat/scripts/base.py`) | 1800s (`HeartbeatConfig.interval_s`와 일치) | 3600s → 7200s → 7200s → 7200s | CRITICAL 로그 ("paused ... manual recovery required"); 루프가 반환되어 서비스는 정지하고 프로세스는 살아있음 |
| 서브에이전트 스위퍼 (`agent/tools/subagent/registry/sweeper.py`) | 60s (`sweeper_interval_seconds`) | 120s → 240s → 480s → 960s | CRITICAL 로그; `_running=False`가 스윕 태스크를 종료 |
| cron 작업 브레이커 (아래) | 작업별, 5s 기본 | 강등 → 비활성 | 작업 자동 비활성 |

알아둘 만한 의미론:

- 하트비트는 tick *내부에서* 성공을 기록하고(tick이 자기 에러를 삼킴), 진짜 tick 실패만 카운트됩니다. 일시정지 후에도 `trigger_now()`는 동작합니다: 수동 호출은 잠자는 루프를 우회합니다.
- `stop_sweeper()`는 백오프 객체를 버리고(`_backoff=None`) 수동으로 재시작한 스윕이 새로 시작되게 합니다. 백오프 객체는 지연 생성되고(`_get_backoff`) import 시점에 만들어지지 않습니다.
- 프로덕션에서 스위퍼는 `server/trigger/channels/core.py`의 `_schedule_sweeper`가 시작하며, 코루틴을 메인 이벤트 루프로 옮깁니다(`run_coroutine_threadsafe`); 이 배선은 `tests/agent/tools/subagent/registry/test_sweeper_wiring.py`가 커버합니다.
- 백오프 상태는 Python 객체에 존재합니다: 프로세스를 재시작하면 하트비트와 스위퍼 브레이커가 리셋됩니다.

### 백그라운드 수준: cron 작업 실패 브레이커

`skills/builtin/core/cron/scripts/base.py`의 작업별 상태 머신(`CronJobFailureState`, 메모리 전용; `enabled` 플래그를 제외하고 `cron_jobs.json`에 기록되지 않음):

| 연속 실패 | 효과 |
|---|---|
| 1-4 | 작업이 평소처럼 실패: 상태를 error로 표시, WS 벨 알림 |
| ≥ 5 (강등) | 백오프 창 안에서는 트리거가 건너뛰어짐: 마지막 실패로부터 `min(5000ms × 2^(n-5), 300000ms)` |
| ≥ 10 | `enabled=False`가 영속화됨; 최선의 노력으로 작업의 payload 채널에 알림 |

- **기록 후 재던지기:** 실패를 먼저 기록한 다음 예외를 그대로 다시 던지므로 상태/에러 보고가 온전하게 유지됩니다.
- **일회성 `at` 작업은 면제** (두 번 발화할 수 없으므로 단일 실패는 루프가 아님).
- 성공은 상태를 완전히 리셋합니다. 수동 `enable_job`이 이를 지우고; REST `reset-failures` 엔드포인트는 *브레이커 자신이* 비활성화한 경우에만 재활성화하므로 운영자의 비활성화는 보존됩니다.

### 프로세스 수준: `CrashLoopBreaker` + 부팅 게이팅

`runtime/process/crash_loop_breaker.py`는 부팅 저널을 `src/data/boot_lifecycle.json`에 영속화합니다(키: `{ts, clean, reason}` 항목을 담은 `boots`, reason은 200자 제한; `last_exit_clean` 일회용 마커):

| 파라미터 | 값 | 의미 |
|---|---|---|
| `TRIP_THRESHOLD` | 3 | 작동에 필요한 불클린 부팅 횟수 |
| `WINDOW_S` | 300 | 5분 윈도우 안에서 |
| `RETENTION_S` | 3600 | 부팅 기록은 1시간 후 정리 |

부팅 시퀀스 (`server/__main__.py`), 순서대로:

1. `was_last_exit_clean()`이 `record_boot(clean=..., reason="startup")`이 마커를 소비하기 **전에** 일회용 마커를 읽습니다.
2. `atexit.register(mark_clean_exit)`: *우아한* 종료는 다음 부팅을 클린으로 표시합니다. 이것이 자가 치유입니다; 한 번만 클린하게 종료하면 오래된 불클린 기록이 5분 윈도우에서 자연 소멸합니다.
3. 작동 시 (5분 내 3회 이상 불클린 부팅): `SHERRY_HTTP_ONLY=1` 설정, CRITICAL 로그, **HTTP 전용 모드**로 부팅:
   - `init_agent_core()`는 여전히 실행되므로 채팅은 계속 동작합니다.
   - 큐레이터와 cron 백그라운드 초기화는 건너뛰어지고; `server/trigger/__init__`는 채널 매니저와 서브에이전트 임포트를 건너뛰므로 하트비트 서비스와 스위퍼도 시작되지 않습니다.
   - HTTP/WS 라우트와 cron REST API는 유지됩니다.

수동 리셋: `src/data/boot_lifecycle.json`을 삭제하거나, 그냥 한 번 클린하게 종료해 윈도우가 자연 소멸하게 두면 됩니다.

### 계층 매트릭스: 어느 계층이 무엇을 잡는가

| 계층 | 메커니즘 | 잡는 것 |
|---|---|---|
| 미들웨어 (그래프 내, 턴별) | `ToolGuardrails`, `IterationBudget`, `MaxTokensBoostMiddleware`, `OutputRepetitionGuard` / `RepetitionGuardWrapper`, `HeartbeatStaleness`, `SubagentCompletionDrain` | 도구 병리, 무한 턴, 잘린 도구 호출 나선, 텍스트 데스 루프, 멈춘 턴, 누락된 완료 주입 |
| 프로세스 (백그라운드 서비스) | `PeriodicBackoff` (하트비트, 스위퍼), cron 실패 브레이커, announce 재시도 사다리 + 멱등성 | 서비스 재시도 폭풍, 실패하는 예약 작업, 중복 완료 전달 |
| 부팅 (프로세스 라이프사이클) | `CrashLoopBreaker`, `server/__main__` 게이팅, `trigger.__init__` 조기 종료 | 크래시-재부팅 루프 |
| 인프라 / 운영 | cron REST 탈출구, HTTP 전용 환경변수, 상태 파일 삭제 | 운영자의 개입이 필요한 꼼짝 못 하는 브레이커 상태 |

## 🚦 완료 게이트: 유계 재시도와 검증된 완료

루프는 *너무 이른 완료*나 *상한 없는 재시도*에서도 생깁니다. 네 개의 품질 게이트가 그 틈을 메우며 TaskFlow와 서브에이전트 수명주기에 올라탑니다. 판정기 모델 장애는 내부에서 `done`으로 페일오픈하지만, TaskFlow 단계 게이트의 누락 / `continue` / `drifted` 판정은 `COMPLETION_JUDGE["on_judge_error"]`(기본 `block`)를 따르므로 실제 부정 결과는 진행을 막습니다.

### 단계 수준: CompletionJudge + 유계 재시도

독립적인 단계 단위 LLM 판정기(`agent/tools/taskflow/step_judge.py`)는 삭제되었습니다. CompletionJudge가 이제 모든 서브에이전트의 통합 완료 게이트입니다: 먼저 결정적 handoff 사실 확인(`evidence_collector.py::verify_step_evidence`: 선언 파일 vs shadow git dirty_paths, 데이터 출처 선언 vs trajectory 도구 호출, `failed_branches` vs trajectory 도구 인자, `expected_evidence_chain` 커버리지, `allowed_paths` 경계(`project_root` 외부 terminal 쓰기 참고 정보 포함))를 수행한 뒤 temperature 0 보조 LLM이 의미 판정(`done` / `continue`; 프롬프트는 `failed`를 금지하며 모델이 반환해도 방어적으로 `done`으로 강제)을 냅니다. 하드 팩트 모순은 **LLM을 호출하지 않고** `FAILED`와 피드백을 직접 반환합니다. 기준이 있는 단계(`taskflow(action="run_task")` 또는 `taskflow(action="resume")`가 설정)에만 작동하며 `run.completion.judge_verdict` / `judge_feedback`를 읽습니다.

- `failed`는 공유 `_retry` 시임으로 단계를 재디스패치하고 `with_judge_feedback`(`## Previous Attempt Feedback`)으로 판정기 피드백을 주입합니다. 단계의 `retry_count`가 `COMPLETION_JUDGE["max_retries"]`(기본 2) 미만인 동안만 계속됩니다.
- 누락 / `continue` / `drifted` 판정은 `COMPLETION_JUDGE["on_judge_error"]`(기본 `block`; `pass`는 구버전 페일오픈)를 따라 판정기의 이유와 함께 단계를 차단합니다.
- 모델 오류나 파싱 불가 응답은 판정기 내부에서 `done`으로 페일오픈합니다. CompletionJudge는 증거 원장을 소비하지 않습니다(Gate C가 대조합니다).

`COMPLETION_JUDGE`: `enabled=True`, `goal_max_turns=5`, `fact_check=True`, `max_retries=2`, `max_result_chars=8000`, `on_judge_error="block"`.

### 서브에이전트 수준: 완료 판정기 + goal loop 예산

`agent/tools/subagent/spawn/completion_judge.py`는 `complete_subagent_run`이 확정하기 전에 자식 실행의 최신 응답을 심사해 `done` / `continue`를 반환합니다. `continue` 판정은 판정기의 `continuation_prompt`를 자식의 다음 인간 턴으로 주입하고, 실행은 같은 checkpoint 스레드에서 계속됩니다.

- `goal_max_turns`(첫 턴 포함)는 안전망입니다. 연속 턴은 감소 부스트로 per-turn 예산을 확장하며, DONE 판정 없이 소진되면 `BUDGET_EXHAUSTED`와 `error="goal_loop_budget_exhausted"`(부스트 불가 시 `goal_loop_budget_exhausted_no_boost`)로 확정됩니다.
- 모든 spawn에서 실행됩니다: 완료 판정기는 항상 작동하고, `sessions_spawn`이 노출하는 것은 예산 덮어쓰기 `goal_max_turns`(기본 5)뿐입니다. 단일 턴 예산(`goal_max_turns=1`)이면 자식은 한 번만 실행됩니다.
- Fail-open: 모델 오류, 파싱 불가 응답은 `done`으로 저하되므로 판정기가 서브에이전트를 루프에 가둘 수 없습니다.

### 파이프라인 수준: 증거 원장과 완료 게이트

원장 자체 — 공유 SQLite 검증 추적(`src/data/registry.db` (`evidence_events` table), WAL, 행 불변 + 지연 보존 기간)이며 스테일은 읽기 시점에 파생됩니다 — 에는 전용 페이지가 있습니다: [증거 원장](../long-running-tasks/gates/evidence-ledger/README.ko.md). 여기서 루프를 닫는 것은 이를 읽는 게이트입니다:

`taskflow_finish.py`는 DONE 전환을 세 검사로 순서대로 게이트합니다:

| 게이트 | 검사 | 거부 사유 |
|---|---|---|
| **A — DAG 완전성** | 모든 단계가 `done` 또는 `blocked` | `step(s) not done/blocked` |
| **B — 차단 없음** | 어떤 단계도 `blocked`가 아님 | `step(s) are blocked` |
| **C — 흐름 증거** | 흐름 증거에 `FAIL`도 `[stale]` 행도 없음 | `failing verification evidence` / `stale evidence` |

포크, 회귀 재실행, 목표 판정은 fail-open입니다: 포크／모델 오류나 명시적 PASS/FAIL이 없는 판정은 완료를 막지 않고 통과시킵니다. Phase 1의 증거 **읽기**는 예외로, 읽을 수 없는 collector는 `evidence_unavailable`로 기록되며 완료를 거부합니다. 옵트인 네 번째 검사 **evidence_reconciliation Phase 2**는 유계 읽기 전용 라이트 포크(호출자의 system prompt를 검증 부록과 함께 상속, `EVIDENCE_RECONCILIATION["fork_max_turns"]` = 10)로 수집 결과가 흐름의 `description`을 충족하는지 확인합니다; `{"verdict":"PASS"|"FAIL","reason":...,"failed_steps":[...]}` 또는 구형 `GOAL_MET:` / `GOAL_NOT_MET:` 한 줄을 받으며, 흐름의 단계 수가 `EVIDENCE_RECONCILIATION["min_steps"]`(3) 이상일 때만 실행되고 그보다 작은 흐름은 자식 수준 판정에 맡깁니다.

### 파이프라인 수준: 완료 drain 프로그램 게이트

`SubagentCompletionDrainMiddleware`는 drain된 각 완료 배치를 세션의 검증 evidence와 대조합니다: 캐리어는 그대로 주입되고, 세션에 통과 evidence가 없으면 그 뒤에 필수 검증 메시지가 덧붙습니다. 게이트는 fail-open이라 evidence 조회가 불가능해도 턴을 막지 않습니다. 주입되는 행은 `metadata.origin`(여기서는 `quality_gate`, 그 밖에 `subagent_completion` / `task_intent` / `todo_continuation`)을 가지며, 그 출처가 영속화되므로 채팅은 이를 "사용자가 쓴 메시지"가 아니라 중립 카드로 표시합니다.

### 계획 수준: SYSTEM verify todo

비어 있지 않은 모든 계획은 끝에 SYSTEM `[VERIFY]` todo를 가진다——최소 작업 항목
수는 없으며, 1개짜리 계획도 검증된다(`metadata.kind="verify"`, 항상 마지막,
priority high). todolist service가 각 변경(`replace`/`add`/`patch`/`remove`) 후
유지한다: 마지막을 보장하고, work todo가 하나도 남지 않았을 때만 제거하며,
`:subagent:`/`:swarm:` 세션에는 삽입하지 않는다. 모델은 위조할 수 없다——도구 schema에 `metadata`가 없고, store는
시스템 전용 인자로만 그 컬럼을 쓰며, `replace`에 복사된 템플릿 줄은 정확히
제거한다. 증거는 모델이 쓸 수 있는 `notes` 필드에 들어간다.

verify todo의 인수 검증은 호출자가 **직접** 수행한다. 이 todo에 reviewer 서브에이전트는 spawn되지도 않고 대기되지도 않는다. 완료 관문은 모든 work todo가 종국인 것, Phase 1 사실 대조로 실행 에이전트 handoff와 evidence ledger가 대조된 것(확인된 모순은 완료를 차단), Intent Anchor(목표/필수/금지)가 이탈하지 않은 것을 요구한다. 직접 cancel은 계획 전체가 취소된 경우에만 허용된다. verify 전용 턴에서는 `PlanContinuationEnforcer`가 자체 검증 지시를 주입해 호출자에게 각 인수 검사 실행, `intent_match` + `intent_deviations` 보고, 실패하거나 이탈한 todo의 증거 첨부 재오픈을 요구한다——재spawn 예산도 "reviewer 없음" 탈출 지시도 없다. 진행 중인 TaskFlow 단계 자식은 `TODOLIST_INFRA["verify_settle_wait_s"]` 동안 안정되기를 기다린다(완료를 차단하지 않으며, 아직 안정되지 않았으면 경고를 주입). 인수 실패는 호출자가 해당 todo를 다시 열어 되돌린다. 통과한 todo는 completed로 유지된다. cancelled verify는 여전히 skill 추출을 막는다(`_detect_todo_all_complete`).

이 관문에서 `dirty_paths(...)`가 변경 경로를 보고하면 `_assert_transition_allowed`는
Gate C의 읽기 전용 도구 면으로 유계 `fork_agent(mode="light")`를 추가 실행하며,
예산은 `TODOLIST_INFRA["verify_fork_max_turns"] = 30`회입니다. 오류나 불명확한
verdict는 fail-open이고, 명시적 `VERIFY_FAIL`는 `failed_todos`에 지정된 todo만
다시 열며 verify는 pending으로 유지됩니다. 변경이 없으면 호출자의 프롬프트 수준
자체 검증은 그대로입니다.

## 📊 우선순위 매트릭스

| 가드 | 고도 | 상태의 집 | 리셋 시점 |
|---|---|---|---|
| `ToolGuardrails` | 턴 (도구 호출) | `state_register_mem` (`tool_guardrail_state`) | 매 턴 (`before_agent`) |
| `IterationBudget` | 턴 (모델 호출 수) | `state_register_mem` | 일반 턴(연속은 누적 유지) |
| `MaxTokensBoostMiddleware` | 모델 호출 (잘림) | `request.model_settings` + `is_stream_turn` 플래그 | 매 턴; 플래그는 `_cleanup`에서 해제 |
| `OutputRepetitionGuard` | 턴 + 세션 (텍스트) | 6개 세션 키 | halt 플래그는 턴별; 해시 히스토리는 세션별 (서브에이전트 해체 시 해제) |
| `RepetitionGuardWrapper` | 스트림 호출 (텍스트) | in-flight + halt 키 | 모델 호출별 |
| `HeartbeatStaleness` | 턴 (월클록) | `heartbeat_*` 키 + 1분 타이머 | 매 턴 |
| `SubagentCompletionDrain` | 턴 (주입) | SteeringQueue 행 (SQLite) | drain 시 행이 CONSUMED로 표시 |
| Announce 재시도 + 멱등성 | 런 (전달) | 메모리 멱등 집합 + run 기록 | 성공 / 재시도 한도 / 24시간 만료 |
| `PeriodicBackoff` (하트비트 / 스위퍼) | 서비스 (틱) | Python 객체 | 성공 / 프로세스 재시작 / `stop_sweeper` |
| cron 실패 브레이커 | 작업 (트리거) | 메모리 내 `CronJobFailureState` | 성공 / `reset-failures` / 수동 `enable_job` |
| `CrashLoopBreaker` | 프로세스 (부팅) | `src/data/boot_lifecycle.json` | 클린 종료 소멸 / 파일 삭제 |

한 턴 안에서 턴 가드들은 서로 직교하며 병렬로 발동합니다: `OutputRepetitionGuard` / `RepetitionGuardWrapper`는 *텍스트*를, `ToolGuardrails`는 *도구 호출*을, `IterationBudget`은 *횟수*를, `HeartbeatStaleness`는 *월클록*을 지킵니다. 먼저 작동하는 것이 턴을 끝내며, 서로를 막지 않습니다. 모두 놓치면 백그라운드 브레이커가 *다음* 트리거를 묶고, 부팅 브레이커가 *다음* 프로세스를 묶습니다.

## 🛠️ 설정과 사용법

- **모든 임계값은 코드 기본값입니다** (dataclass / 생성자 파라미터); 환경 변수는 의도적으로 두지 않았습니다. 특히 `config/schema.py`의 `max_tool_iterations = 40`은 미들웨어가 소비하지 *않고*(예산은 명시적으로 전달됨: 메인 210 / executor 150 / 기타 워커 120), `HeartbeatConfig.interval_s = 1800`은 하트비트 서비스 기본값과 일치하지만 서비스는 기본값으로 생성됩니다.
- `TOOL_CALL_TIMEOUT_MINUTES` (`sherry.jsonc` 기본 5)는 현재 **문서 전용**입니다: 이를 소비하는 코드가 없습니다. 실제로 활성인 도구별 상한은 상수입니다(웹 검색 15s, 터미널과 python REPL은 동일한 120s 기본값 공유). 이것을 루프 경계로 삼지 마세요.
- 워커는 미들웨어로 `OutputRepetitionGuard`를 받고; 메인 에이전트는 `RepetitionGuardWrapper`로 래핑됩니다(미들웨어 훅은 원시 스트림 청크를 볼 수 없음).
- `MaxTokensBoostMiddleware`는 환경 변수 노브를 가진 유일한 가드입니다: `MAIN_LLM_OUTPUT_MAX_TOKEN`(기본 8192)이 임포트 시 읽혀 부스트 base가 됩니다; 상한(32768)과 재시도 횟수(3)는 코드 상수입니다.
- `ToolGuardrails` 노브: `warnings_enabled` (기본 True), `hard_stop_enabled` (기본 False, BLOCK은 차단으로 유지), `recovery_mode_enabled` (기본 True), `recovery_max_violations` (기본 1), `streak_warn_after` (3), `streak_max_warnings_per_turn` (3). 도구는 자체 metadata로 시그니처 임계값을 덮어쓸 수 있습니다(terminal은 5 선언). 경고 예산을 다 쓰면 그 정확한 반복 도구 + 인자 시그니처가 턴이 끝날 때까지 BLOCK됩니다(다른 인자 변형은 계속 허용). `result_repetition_warn_after`(3)와 `result_repetition_block_after`(6)가 결과 반복을 제어합니다.
- Announce 전달 노브 (서브에이전트 announce 설정): `announce_retry_max=3`에 5s / 10s / 20s 일시적 지연, 그리고 `max_announce_retry_count=10`과 24시간 run 만료.

수동 복구 치트시트:

| 상황 | 조치 |
|---|---|
| cron 작업이 브레이커에 의해 자동 비활성화됨 | `POST /cron/reset-failures {"id": ...}` (브레이커가 비활성화한 작업만 재활성화) |
| cron 작업의 브레이커 상태 조회 | `POST /cron/failure-state {"id": ...}` (모르는 작업 → 404, 한 번도 실패한 적 없는 작업 → 0으로 초기화된 상태) |
| 하트비트 일시정지 (틱 5회 실패) | 프로세스 재시작; `trigger_now`는 여전히 일회성 틱을 발화 |
| 스위퍼 정지 (백오프 소진) | 프로세스 재시작; 새 스윕이 새 백오프로 시작 |
| 부팅 게이트 작동 (HTTP 전용) | 한 번 클린하게 종료, 또는 `src/data/boot_lifecycle.json` 삭제 |

## 🧪 테스팅

| 스위트 | 커버 범위 |
|---|---|
| `tests/agent/middlewares/test_tool_guardrails.py` | 병리 감지, 격상 사다리, 복구 모드 |
| `tests/runtime/test_periodic_backoff.py` | 간격 수학, 소진, 성공 리셋 |
| `tests/runtime/test_crash_loop_breaker.py` | 작동 윈도우 / 보존, 클린 마커, 손상된 상태 |
| `tests/skills/builtin/core/cron/test_cron_failure_breaker.py` | 강등 → 비활성, 리셋 의미론 |
| `tests/skills/builtin/core/heartbeat/test_heartbeat_backoff.py` | 서비스 백오프 배선, 소진 일시정지 |
| `tests/agent/tools/subagent/test_sweeper_backoff.py` | 스위퍼 백오프 배선, 루프 정지 |
| `tests/agent/tools/subagent/registry/test_sweeper_wiring.py` | 스위퍼 시작 배선 |
| `tests/server/test_crash_gating.py` | 부팅 게이팅, HTTP 전용 모드 |
| `tests/server/test_cron_api.py` | Cron REST, failure-state / reset-failures 포함 |
| `tests/agent/middlewares/test_token_limit_continuation.py` | 잘림 감지, 텍스트 continuation 루프, 부스트 재호출(callbacks 제거 포함) |
| `tests/agent/tools/subagent/test_max_tokens_boost_wiring.py` | 자식 에이전트 미들웨어 배선, 비스트리밍 기본값 |

## ⚠️ 정직함과 한계

- **턴 가드는 설계상 턴 범위입니다**: 새 턴은 새 가드 상태로 시작합니다. 턴 간 반복 감지는 `OutputRepetitionGuard`의 영역(세션 범위 히스토리)이지 도구 가드레일의 영역이 아닙니다.
- **메모리 내 브레이커 상태는 재시작을 살아남지 못합니다**: 가드레일/반복/반복 예산 상태는 애초에 턴 또는 세션 범위이고; cron 실패 카운터는 프로세스 재시작 시 사라지지만(영속화된 `enabled` 플래그는 사라지지 않음); 하트비트/스위퍼 백오프는 Python 객체에 존재합니다. 따라서 재시작은 언제나 리셋이며, 때로는 너무 관대한 리셋입니다.
- **소진된 서비스는 재시작까지 멈춥니다**: 일시정지된 하트비트나 정지된 스위퍼에는 런타임 재무장 API가 없습니다("manual recovery required"는 문자 그대로입니다). 프로세스 자체는 계속 서빙합니다.
- **크래시 게이트는 윈도우 기반입니다**: 5분보다 멀리 떨어진 크래시 루프는 절대 작동하지 않고, 상태 파일을 지우는 슈퍼바이저는 이를 리셋합니다. 이 파일은 브레이커의 기억이자 수동 탈출구입니다.
- **`hard_stop_enabled`는 기본 False입니다**: 엄격 모드에서는 동일 도구 실패와 hard-stop으로 변환된 BLOCK만 HALT에 도달합니다; 다른 병리는 BLOCK에서 멈춥니다(복구 모드의 영향을 받음).
- **콘텐츠 정규화는 양날의 검입니다**: 공백/구두점 제거는 해시를 포맷 노이즈에 강하게 만들지만, 매번 *말을 바꿔* 루프를 도는 모델은 해시 기반 감지를 피해갑니다. 내부 세그먼트/연속 실행 감지기가 부분적으로 이를 커버합니다; 완전히 바꿔 말한 루프는 범위 밖입니다.
- **복구 모드는 모델에게 실패의 여지를 줍니다**: 완고한 병리는 HALT 전에 관리되는 재시도 한 번을 치러야 합니다. 즉시 벽을 원하는 운영자는 `recovery_mode_enabled=False`로 설정해야 합니다.
- **`TOOL_CALL_TIMEOUT_MINUTES`는 선언만 있고 읽히지 않습니다**: `sherry.jsonc`에 존재하고(루트 README에도 설명됨) 하지만 오늘날 이를 소비하는 코드는 없습니다; 위에 나열된 도구별 상수가 실제 경계입니다.
- **HTTP 전용 모드는 축소된 풋프린트이지 잠금이 아닙니다**: 채팅, HTTP/WS 라우트, cron REST는 설계상 유지됩니다; 목표는 *크래시 루프*를 끊는 것이지 프로세스를 완전히 격리하는 것이 아닙니다.
