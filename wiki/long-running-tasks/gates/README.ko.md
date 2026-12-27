# 🚦 판정 게이트 — 스텝이나 플로우가 "완료"인지 누가 결정하는가

[English](README.md) · [中文](README.zh.md) · **한국어** · [日本語](README.ja.md)

> [장시간 작업](../README.ko.md)의 일부: "결과가 돌아왔다"에서 "이 스텝/플로우는 완료"까지의 모든 게이트 — 호출자가 선언한 결말, Tier 1 스키마 게이트, 실패 분류기, CompletionJudge(폐지된 스텝 판정기를 대체하는 통합 완료 게이트), `taskflow(action="finish")`의 dag_completeness / unresolved_steps / evidence_reconciliation / evidence_reconciliation Phase 2 — 그리고 그들 사이의 우선순위.

주장은 사실이 아닙니다. 자식 서브에이전트가 "완료했습니다"라고 말해도, 그것이 의미가 있는지 판단하는 것은 엔진입니다. 경계마다 한 번씩, 두 층위로 판정합니다:

| 층위 | 질문 | 게이트 |
| :--- | :--- | :--- |
| **스텝**(`taskflow(action="resume")`) | 이 결과가 호출자의 요구를 충족했는가? | 선언된 `step_outcome` → Tier 1 스키마 → 실패 분류기 → Tier 2 CompletionJudge |
| **플로우**(`taskflow(action="finish")`) | 이 DAG가 실제로 끝났는가? | A DAG 완전성 → B 미해결 스텝 → C 증거 → E 목표 판정 |

**소스 코드:** `agent/tools/taskflow/tools/taskflow_resume.py`, `agent/tools/taskflow/tools/taskflow_finish.py`, `agent/tools/taskflow/tools/_retry.py`, `agent/tools/subagent/spawn/completion_judge.py`, `agent/tools/taskflow/evidence_collector.py`, `config/features/agent_side/completion_judge.py`, `config/features/agent_side/evidence_reconciliation.py`. 아래의 모든 상수·판정·거부 문구는 이 코드와 대조해 검증했습니다.

## 우선순위 (기억할 단 하나의 규칙)

**호출자가 선언한 결말은 모든 게이트에 우선하며, 그 외에 다른 게이트를 단락시키는 것은 없습니다.** `step_outcome`은 호출자가 실행이 어떻게 끝났는지 말하는 수단입니다 — `failure`는 스텝을 `failed`로 만들고 판정기를 완전히 건너뛰며, `skipped`는 `skipped`로 만들고(의존 스텝은 `skipped`로 연쇄), `success` / `partial`은 결과에 기록한 뒤 게이트는 평소대로 돕니다. 알 수 없는 값은 어떤 상태 변경보다 먼저 거부됩니다. 아래 내용은 모두 호출자가 아무것도 선언하지 않았을 때의 이야기입니다.

## 스텝 층위(`taskflow(action="resume")`)

### 0. 실패 감지 — 애초에 실패인가?

Tier 1 스키마 검증이**먼저 실행되며**(아래 참조), `schema_validated`를 산출합니다. 그 결과는 실패 분류기가 소비하는 두 신호 중 하나입니다 — 다른 하나는 결과 텍스트:

- **구조.** `schema_validated=false`(Tier 1의 출력)는 텍스트 분류가 볼 수 없는 실패이며 여기서 재디스패치됩니다 — **판정 호출 전**이므로 깨진 형태가 판정 토큰을 쓰지 않습니다.
- **결과 텍스트.** `classify_failure`(`_retry.py`)는 패턴 표에 대한 소문자 부분 문자열 스캔이며, 부정된 표현을 미리 제거합니다(`cannot connect`를 연결 실패로 읽으면 안 됩니다). 패턴 표 밖의 표현으로 된 실패는 잡히지 않습니다 — 분류기는 휴리스틱이지 판정이 아닙니다.

`retry_policy`를 가진 스텝은 분류된 실패를 확정하지 않고 대체 자식에게 재디스패치합니다(정책 예산이 남아 있는 동안). `taskflow(action="wait_all")`은 텍스트를 반환하지 않은 죽은 자식을 분류할 수 없으므로 예산이 남아 있으면 항상 하나를 소비합니다. 정책이 없으면 실패를 기록하고 스텝은 확정됩니다(호출자가 달리 말하지 않았다면 `failed`).

### Tier 1 — 구조(무료)

스텝이 `response_schema`를 선언하면 결과를 파싱하고(호출자가 `structured_result`를 넘겼다면 그것, 아니면 결과 텍스트) 그 스키마로 검증합니다(`validate_structured_output`):

- **불일치**는 오류와 함께 `schema_validated=false`로 기록되고 실패로 취급되며 재시도 유형은 `schema_error`입니다 — 판정 호출은 절대 쓰지 않고, 재시도되지 않은 불일치는 스텝을 `failed`로 만듭니다.
- **불일치는 재시도에게 알려줍니다.** schema 실패는 판정보다 먼저 단락되므로 `judge_feedback`은 비어 있습니다. 그래서 대체 자식의 작업에는 검증기 자체의 메시지(`Your previous output failed schema validation: <필드 경로, expected/got>.`)가 `## Previous Attempt Feedback`으로 실리고, 자식은 스텝의 spawn 계약 일체(`response_schema` → 구조화 출력 요구, 기능 역할, 모델 재정의, 실행 타임아웃)를 상속합니다 — schema도 실패 이유도 볼 수 없는 재시도는 추측할 수밖에 없습니다.
- **형태는 생성 시점에도 강제됩니다.** 스텝이 `response_schema`를 선언하면 자식 에이전트는 **병합 엔벨로프**(`inject_handoff_and_result_into_schema`: 업무 schema와 `status`/`summary`/`details`/`errors`/`next_steps`, `handoff` 하위 객체)를 LangChain의 `response_format`으로 받습니다(원시 schema는 `AutoStrategy`로 해석되어, 공급자가 지원하면 네이티브 구조화 출력, 아니면 구조화 출력 도구 호출). 업무 schema가 없는 자식도 통합 `MERGED_SCHEMA`(`status`/`summary`/`handoff` 필수)를 받습니다. `StructuredOutputInjectMiddleware`가 자식의 매 모델 호출에서 병합 엔벨로프를 유지하고 선언된 전략 정체성을 보존하며, schema 프롬프트는 스텝 task HumanMessage 끝에 실립니다(system prompt에는 두지 않음). Tier 1 검사는 두 번째 그물로 남아, 공급자 가장자리 사례나 구조화 출력 도구를 호출하지 않는 모델을 잡습니다. 라이프사이클은 병합 엔벨로프를 검증하고, 원래 업무 schema가 선언하지 않은 `handoff`와 래퍼 필드를 제거해 resume에는 순수 업무 JSON만 남기며, 정규화된 handoff를 `run.completion.handoff`에 저장하고 구형 업무 전용 JSON도 허용합니다. `sessions_spawn`도 같은 `output_schema` 필드를 노출하므로 도구 기반 자식도 같이 구속됩니다. 구조화 출력이 거부되면 **단계적으로 강등**됩니다: 레벨 0(기본)은 병합 schema를 LangChain에 넘기고, 전략을 지목하는 400이 오면 레벨 1(자식이 직접 `response_format={"type":"json_object"}`를 보내고 schema는 작업 메시지에 남기며 결과를 로컬 검증)로, 다시 실패하면 레벨 2(레벨 1 + 사고 끔)로 내려갑니다. 단계는 `(provider, model)`별로 `src/data/subagent_model_caps.json`에 영속화되며 재시도 시계를 가집니다. 24시간 → 48시간 → 7일 후 한 단계 내려가고, spawn 성공 시 그 하위 레벨이 확정됩니다. 일시적인 429 / 레이트 리밋 / 타임아웃 / 연결 오류는 강등을 유발하지 않습니다. 시스템 설정 → 모델 설정에서 목록을 보고 지울 수 있습니다.
- **일치**는 `structured_result` + `schema_validated=true`를 저장하고 Tier 2로 넘어갑니다. 구조만으로 내용이 옳다는 것이 증명되지 않습니다 — 그것이 두 번째 층이 존재하는 이유입니다.

### Tier 2 — CompletionJudge(통합 완료 게이트)

CompletionJudge는 이제 모든 서브에이전트의 통합 완료 게이트입니다. 옛 `judge_step_result` / `step_judge.py` 스텝 단위 LLM은 삭제되었습니다. 먼저 결정적 handoff 사실 확인(`evidence_collector.py::verify_step_evidence`: 선언 파일 vs shadow git dirty_paths, 데이터 출처 선언 vs trajectory 도구 호출, `failed_branches` vs trajectory 도구 인자, `expected_evidence_chain` 커버리지, `allowed_paths` 수정 경계 및 예상 외 영향(`project_root` 외부 terminal 쓰기 포함))을 수행합니다. 명시적 모순만 하드 실패이며, 실패 분기와 예상 외 영향은 판정기 참고 정보입니다. 하드 팩트 모순은 **LLM을 호출하지 않고** `FAILED`와 피드백을 직접 반환합니다. 그 외에는 temperature 0 보조 LLM이 결과를 심사하고(검증된 `structured_result`가 있으면 그것, 아니면 결과 텍스트) 의미 판정(`done` / `continue`; 프롬프트는 `failed`를 금지하며 모델이 반환해도 방어적으로 `done`으로 강제)을 냅니다. `CONTINUE` 규칙은 명시적 경계(제한/부분 활성 설정, 순서 또는 범위 종료 상호작용, specific-vs-blanket 우선순위 또는 카운터/상태 분류, 기본/빈/폴백 입력)에 대한 표적 증거도 요구하며, 일반 작업은 추가 테스트가 없다는 이유만으로 continue하지 않습니다. 기준이 있는 스텝에서는 `taskflow(action="resume")`이 `run.completion.judge_verdict` / `judge_feedback`를 읽습니다:

| 판정 | 효과 |
| :--- | :--- |
| **`done`** | 스텝을 `done`으로 만들고 의존 스텝을 해제합니다 |
| **`failed`** | 공유 `_retry` 시임으로 재디스패치하고 판정기의 `judge_feedback`을 `## Previous Attempt Feedback`으로 대체 작업에 덧붙입니다(`with_judge_feedback`). `retry_count`가 `COMPLETION_JUDGE["max_retries"]`(기본 2)에 도달할 때까지 계속되며, 예산이 소진되면 스텝은 `blocked`가 됩니다 |
| **`continue` / `drifted` / 누락** | `COMPLETION_JUDGE["on_judge_error"]`를 따릅니다(기본 `block`; `pass`는 구버전 페일오픈)——차단된 스텝은 판정기의 이유를 기록해 호출자가 수정·그 가지 취소·재계획을 하도록 합니다 |

동작을 바꾸는 세부사항:

- **결정적 검사가 먼저 실행됩니다.** `verify_step_evidence`는 handoff 선언 파일 vs shadow git dirty_paths, 데이터 출처 선언 vs trajectory 도구 호출, `failed_branches` vs trajectory 도구 인자, `expected_evidence_chain` 커버리지, `allowed_paths` 수정 경계 및 예상 외 영향(`project_root` 외부 terminal 쓰기 포함)을 대조합니다. 이는 모델 의견이 아닌 사실입니다. `1b_failed_branches` / `external_write`는 참고 정보이며 `hard_failures`에 들어가지 않습니다. CompletionJudge는 증거 원장을**소비하지 않습니다** — 그 사람이 읽는 트레일은 Gate C 대조 전용입니다([증거 원장](../gates/evidence-ledger/README.ko.md) 참조).
- **모델 오류 시에만 페일오픈.** 모델 오류나 파싱 불가능한 응답은 판정기 내부에서 `done`으로 강등됩니다. 스텝 게이트에서는 누락 / `continue` / `drifted` 판정이 `COMPLETION_JUDGE["on_judge_error"]`(기본 `block`)를 따르고, 결정적 하드 모순만이 `failed`를 만듭니다.
- **확정된 스텝만.** 게이트 판정은 스텝이 실제로 확정되었을 때 소비됩니다(`redispatched_key is None`). 재시도 정책으로 재디스패치된 스텝은 기준을 보존한 채 최종 resume에서 판정됩니다.
- **`taskflow(action="resume")`에 `validation_criteria`를 넘기면** 그 호출의 저장값을 **덮어씁니다** — 자식이 실제로 한 일에 따라 기준을 조이거나 바로잡기 위해서입니다.
- **결과 텍스트 예산.** `COMPLETION_JUDGE["max_result_chars"]`(8000)가 판정 프롬프트가 보는 범위를 정합니다。

### 그리고: `done`은 "설정된 게이트를 통과했다"는 뜻

스텝의 `done`은 그 자체로 "작업이 옳다"는 뜻이 아닙니다. **어떤** 기대도 설정되지 않았다면(`response_schema`, `judge_criteria` / `validation_criteria`, `retry_policy`) 옛 의미 — "결과가 주입되었다" — 로 강등되므로, 오류를 보고한 자식도 `done`이 되어 후속 스텝을 해제할 수 있습니다. 기대를 선언하거나(`response_schema`는 무료로, 판정 호출 전에 검증됩니다) `step_outcome="failure"`를 보고하면 폐루프가 그것을 잡습니다: `failed` / `skipped` / `cancelled`는 실제 스텝 상태가 되고, 실패는 의존 스텝을 절대 해제하지 않으며, `taskflow(action="finish")`는 미해결 스텝을 안고 완료하는 것을 거부합니다. goal loop 예산 소진은 대신 `step_outcome="blocked"`를 보고합니다. 단계는 부분 결과를 유지하고 의존 단계는 blocked로 남아 에이전트가 재시도·재계획·취소를 선택할 수 있습니다.

## 플로우 층위(`taskflow(action="finish")`)

`taskflow(action="finish")`는 DONE 전환을 네 검사로 순서대로 게이트합니다:

| 게이트 | 검사 | 거부 사유 |
| :--- | :--- | :--- |
| **A — DAG 완전성** | 모든 스텝이 `done` 또는 `blocked` | `step(s) not done/blocked` |
| **B — 미해결 스텝 없음** | `failed`·`skipped`·`cancelled`·`blocked` 스텝이 없음 | 해당 스텝을 id로 지목하고 기록된 이유를 함께 제시 |
| **C — 증거** | 플로우 증거에 `FAIL`, `[broken]`, `[stale]` 행이 없음([증거 원장](../gates/evidence-ledger/README.ko.md) 참조) | `failing verification evidence` / `confirmed regression` / `stale evidence` |
| **E — 목표 판정** | 유계 읽기 전용 라이트 포크가 수집 결과가 플로우의 `description`을 충족하는지 확인 | `taskflow(action="replan")`을 지목하는 거부 |

`evidence_reconciliation Phase 2`와 회귀 재실행은 **페일오픈**입니다: 포크／모델 오류, 파싱 불가능한 판정, 명시적 verdict가 없는 경우도 완료를 막지 않고 통과시킵니다. Phase 2는 호출자의 system prompt를 고정 검증 부록과 함께 상속하고(해결할 수 없으면 전용 폴백 prompt 사용), `{"verdict":"PASS"|"FAIL","reason":...,"failed_steps":[...]}` 또는 구형 `GOAL_MET:` / `GOAL_NOT_MET:` 한 줄을 받습니다. `EVIDENCE_RECONCILIATION["fork_max_turns"]`(10)가 포크의 반복 상한입니다. `evidence_reconciliation`의 증거 **읽기**는 다릅니다: 읽을 수 없는 collector는 플로우 state에 `evidence_unavailable`로 기록되며 완료를 **거부**합니다 — 검증할 수 없는 완료를 통과시키지 않습니다. 정말로 **비어 있는** 원장은 통과합니다. `evidence_reconciliation Phase 2`는 `description`이 있고 스텝 수가 `EVIDENCE_RECONCILIATION["min_steps"]`(3) 이상인 플로우에서만 돕니다 — 한두 스텝짜리 플로우는 자식 층위 [완료 판정기](../../subagent/README.ko.md)가 이미 덮고 있고, 같은 작업에 두 번째 판정을 얹는 것이 바로 그 중복이기 때문입니다. `EVIDENCE_RECONCILIATION["enabled"]`가 마스터 스위치이고 `EVIDENCE_RECONCILIATION["max_result_chars"]`(4000)가 넘겨지는 각 결과의 창입니다.

## 이웃 게이트 (다른 페이지, 같은 생각)

이 페이지가 소유하는 것은 TaskFlow의 게이트입니다. "주장은 사실이 아니다"라는 규칙은 다른 곳에서도 반복되며, 각자 있는 자리에 기록되어 있습니다:

- **[증거 원장](../gates/evidence-ledger/README.ko.md)** — 기록된 검증 트레일. 그 요약은 `evidence_reconciliation`의 입력입니다. CompletionJudge는 그것을 소비하지 않으며, 결정적 검사는 `verify_step_evidence`를 통해 실행됩니다.
- **[서브에이전트 완료 게이트](../../subagent/README.ko.md)** — 자식 층위의 두 겹: CompletionJudge 목표 루프(DONE / CONTINUE, `COMPLETION_JUDGE["goal_max_turns"]`로 유계; 자식의 원장이 통과·비스테일 행을 보이면 첫 호출을 건너뜀)와 완료 drain의 프로그램 게이트(`SubagentCompletionDrainMiddleware`, 부모 측).
- **[TodoList 강제 계층](../todolist/enforcement/README.ko.md)** — 계획 측: E1–E7 강제 계층(턴 종료 연속 게이트와 그 예산 포함).
- **루프 방지** — [wiki/loop-prevention](../../loop-prevention/README.ko.md)가 가드들의 고도 매트릭스(턴 / 스텝 / 서브에이전트 / 파이프라인)와 계층별 페일오픈 정책을 모아 둡니다.

## 설정

| 노브 | 기본값 | 효과 |
| :--- | :--- | :--- |
| `COMPLETION_JUDGE["max_retries"]` | 2 | TaskFlow resume가 스텝을 차단하기 전 `failed` 판정을 재시도하는 횟수 |
| `COMPLETION_JUDGE["max_result_chars"]` | 8000 | 판정 프롬프트의 결과 텍스트 창 |
| `COMPLETION_JUDGE["on_judge_error"]` | `block` | 누락 / `continue` / `drifted` 판정을 resume가 어떻게 다루는지(`pass` = 구버전 페일오픈) |
| `EVIDENCE_RECONCILIATION["enabled"]` | True | evidence_reconciliation Phase 2의 마스터 스위치 |
| `EVIDENCE_RECONCILIATION["min_steps"]` | 3 | evidence_reconciliation Phase 2가 도는 최소 플로우 규모 |
| `EVIDENCE_RECONCILIATION["max_result_chars"]` | 4000 | 목표 판정 프롬프트의 결과별 창 |
| `EVIDENCE_RECONCILIATION["fork_max_turns"]` | 10 | 읽기 전용 라이트 포크의 반복 상한 |

## 테스트

`tests/agent/tools/taskflow/`가 이 계층을 고정합니다: `test_validation.py`(기준 저장, 판정, 덮어쓰기, 페일오픈), `test_evidence_collector.py`(결정적 handoff / 데이터 출처 / 커버리지 / 경계 검사), `test_completion_judge.py`(판정 파싱, 하드 모순 FAILED, 프롬프트 조립), `test_resume_with_judge.py`(resume + 판정: done / failed, 재시도 피드백 주입, 예산 소진), `test_finish_gate.py`(게이트 dag_completeness / unresolved_steps / evidence_reconciliation), `test_retry_policy.py`(분류 + 재디스패치), `test_expectation_closure.py`(기대→실제 폐루프 규칙), `test_chain_smoke.py`(판정 → 재시도 피드백 → 목표 루프 → 완료 게이트를 스텁 보조 LLM에 대해 통과시키는 스모크).
