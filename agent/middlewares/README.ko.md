# EMA Agent 미들웨어 시스템

[![Python 3.13+](https://img.shields.io/badge/Python-3.13%2B-blue)](<>)
[![LangChain 1.3+](https://img.shields.io/badge/LangChain-1.3%2B-orange)](<>)

[**English**](README.md) · [**中文**](README.zh.md) · [**한국어**](README.ko.md) · [**日本語**](README.ja.md)

EMA AI Agent의 미들웨어 계층: 모델 호출과 도구 호출의 모든 단계에 개입하는 `AgentMiddleware` 컴포넌트 — 컨텍스트 엔지니어링, 멀티모달 입력 처리, 반복 예산, 도구 가드레일, 트랜스크립트 복구, 작업 디렉터리 변경 알림, 하트비트 스테일니스 감지, 휴먼인더루프 승인, 모델 경계와 도구 반환 두 시점의 메시지 영속화(`MessagePersistenceMiddleware`), 컨텍스트 요약, 모델 폴백이 있는 분류 기반 LLM 오류 재시도(`LLMRetryMiddleware`) — 그리고 출력 반복 가드와 스트림 수준 그래프 래퍼(`RepetitionGuardWrapper`, `ContextLimitGuardWrapper`).

> 이 문서의 모든 서술은 소스 코드를 기준으로 검증되었습니다(설치된 `langchain 1.3.9`, `agent/core.py`, `agent/tools/subagent/spawn/core.py`, 그리고 `agent/middlewares/` 하위 모듈). 아래에 등장하는 클래스명·파일명·기본값·상태 키는 모두 실제 코드에 존재합니다.

---

## 목차

- [아키텍처 개요](#아키텍처-개요)
- [미들웨어 체인](#미들웨어-체인)
- [미들웨어 레퍼런스](#미들웨어-레퍼런스)
  - [system_prompt_injection](#system_prompt_injection)
  - [WorkspaceNoticeMiddleware](#workspacenoticemiddleware)
  - [PlanModeToolGate](#planmodetoolgate)
  - [MultimodalProcessor](#multimodalprocessor)
  - [IterationBudget](#iterationbudget)
  - [StructuredOutputInjectMiddleware](#structuredoutputinjectmiddleware)
  - [ToolGuardrails](#toolguardrails)
  - [ToolCallNormalize](#toolcallnormalize)
  - [PathGuard](#pathguard)
  - [SubagentCompletionDrainMiddleware](#subagentcompletiondrainmiddleware)
  - [TaskIntentMiddleware](#taskintentmiddleware)
  - [PlanContinuationEnforcer](#plancontinuationenforcer)
  - [DynamicReminderMiddleware](#dynamicremindermiddleware)
  - [HeartbeatStaleness](#heartbeatstaleness)
  - [HumanInTheLoop](#humanintheloop)
  - [MessagePersistenceMiddleware](#messagepersistencemiddleware)
  - [ContextEvictionMiddleware](#contextevictionmiddleware)
  - [LLMRetryMiddleware](#llmretrymiddleware)
  - [Summarization](#summarization)
  - [MaxTokensBoostMiddleware](#maxtokensboostmiddleware)
  - [InvalidToolCallRepairMiddleware](#invalidtoolcallrepairmiddleware)
  - [ThinkingControlMiddleware](#thinkingcontrolmiddleware)
  - [OutputRepetitionGuard와 RepetitionGuardWrapper](#outputrepetitionguard와-repetitionguardwrapper)
  - [ContextLimitGuardWrapper](#contextlimitguardwrapper)
- [공유 상태 시스템](#공유-상태-시스템)
- [설정](#설정)
- [수명주기 및 데이터 흐름](#수명주기-및-데이터-흐름)
- [커스텀 미들웨어 작성](#커스텀-미들웨어-작성)
- [부록](#부록)

---

## 아키텍처 개요

### 미들웨어란?

미들웨어는 `langchain.agents.middleware.AgentMiddleware`를 상속하여 에이전트 루프의 명확히 정의된 지점에서 후킹합니다. 시스템은 네 개의 후크 패밀리를 사용합니다(모두 동기/비동기 형태 제공):

| 후크 패밀리    | 동기                           | 비동기                           | 실행 시점                                                              |
| -------------- | ------------------------------ | -------------------------------- | ---------------------------------------------------------------------- |
| 에이전트 전/후 | `before_agent` / `after_agent` | `abefore_agent` / `aafter_agent` | 대화 턴당 1회, 모델–도구 루프 전체를 감쌈                              |
| 모델 전/후     | `before_model` / `after_model` | `abefore_model` / `aafter_model` | 개별 모델 요청을 감쌈                                                  |
| 모델 호출 래핑 | `wrap_model_call`              | `awrap_model_call`               | 모델 요청 자체를 인터셉트(메시지 / 시스템 프롬프트 수정, LLM 쇼트서킷) |
| 도구 호출 래핑 | `wrap_tool_call`               | `awrap_tool_call`                | 각 도구 실행을 인터셉트                                                |

### 후크 순서 시맨틱스

설치된 `langchain 1.3.9` 소스(`langchain/agents/factory.py` 및 `langchain/agents/middleware/types.py`)를 기준으로 검증됨:

- `before_agent` 후크는 **리스트 순서**대로 실행됩니다 — 먼저 등록된 미들웨어가 먼저 실행됩니다.
- `after_agent` 후크는 **리스트 역순**으로 실행됩니다 — 마지막에 등록된 미들웨어의 `after_agent`가 먼저 실행됩니다(컴파일된 그래프의 출구 노드 체인입니다).
- `after_model` 후크는 미들웨어당 하나의 그래프 노드로 컴파일되어 **리스트 역순**으로 연결됩니다 — `model` → `after_model[last]` → … → `after_model[first]`. 따라서 이 후크를 구현하는 마지막 미들웨어가 모델 응답 후 가장 먼저 실행되는 후크입니다.
- `wrap_model_call` / `wrap_tool_call`은 **리스트의 첫 번째 미들웨어가 최외곽 계층**, 마지막이 최내곽(LLM / 도구에 가장 가까움)으로 합성됩니다.

> ⚠️ 구형 미들웨어 프레임워크에는 `awrap_before_agent` 스타일 후크가 있었지만, LangChain 1.3에는 없습니다. 비동기 형태는 단순히 `a` 접두사를 붙입니다: `abefore_agent`, `abefore_model`, `aafter_model`, `aafter_agent`, `awrap_model_call`, `awrap_tool_call`.

### 상태 영속화

미들웨어 상태는 LangGraph 그래프 상태에 두지 **않습니다**(프레임워크가 관리하는 일부 키 제외). 호출 간 상태는 세션 단위 런타임 레지스터에 보관됩니다:

- `state_register_mem` (`StateRegisterMeM`) — 인메모리 딕셔너리. 휘발성(프로세스 재시작 시 초기화).
- `state_register_db` (`StateRegisterDB`) — SQLite 기반(`src/data/state_register.db`), 재시작 후에도 유지.
- `timer_call_register` (`TimerCallRegister`) — 백그라운드 카운트다운 타이머(1–60분). `HeartbeatStaleness`가 사용.

자세한 내용은 [공유 상태 시스템](#공유-상태-시스템)을 참고하세요.

---

## 미들웨어 체인

### 메인 에이전트 (`agent/core.py`)

```python
middleware = [
    PlanContinuationEnforcer(),
    system_prompt_injection,
    WorkspaceNoticeMiddleware(),
    PlanModeToolGate(),
    MultimodalProcessor(),
    IterationBudget(ITERATION_BUDGET["main_agent_max_iterations"]),
    TokenBudget(),
    ToolGuardrails(),
    ToolResourceLockMiddleware(),
    MediaBudgetProjectionMiddleware(),
    UserHooksMiddleware(),
    ContextEvictionMiddleware(),
    ToolCallNormalize(),
    PathGuard(),
    SubagentCompletionDrainMiddleware(),
    TaskIntentMiddleware(),
    DynamicReminderMiddleware(),
    InputSafetyFilter(),
    LLMModerationMiddleware(),
    OutputRepetitionGuard(),
    MaxTokensBoostMiddleware(),
    ThinkingControlMiddleware(temperature=temperature),
    HeartbeatStaleness(),
    HumanInTheLoop(HITLConfig()),
    MessagePersistenceMiddleware(),
    LLMRetryMiddleware(fallback_chain=fallback_chain),
    OutputSafetyFilter(),
    Summarization(
        need_update_system_prompt=True,
        model=compression_llm or auxiliary_llm,
        main_llm_context_window=main_llm_max_tokens,
        trigger=[("tokens", resolve_compression_threshold(
            main_llm_max_tokens, max_output_tokens,
            fallback_ratio=COMPRESSION_TRIGGER_RATIO,
        )[0])],
    ),
    InvalidToolCallRepairMiddleware(),
    TerminalGate(include_code_intel=False),
]
# ExecutionAdvisorGate is appended BEFORE TerminalGate when
# EXECUTION_ADVISOR["enabled"] is on. The terminal gate is LAST and blocks any
# terminal grep invocation while ripgrep is usable (compound commands,
# pipelines, subshells, xargs and find -exec included); when ripgrep is
# unavailable (or a terminal result reports rg missing) it degrades to
# pass-through. It also blocks terminal file-write commands (sed -i, >, >>,
# tee, cp/mv, rm, ...) and tells the agent to use patch_file/write_file.
# On a child with code-intel tools + an existing index, rg symbol searches
# additionally receive an advisory code-intel tip (explore/callers/impact);
# the rg command still runs, and main never gets the tip.
# create_agent(model=main_llm, tools=tools, middleware=middleware, ...)
# 컴파일된 그래프는 apply_graph_wrappers()가 래핑합니다 (안쪽 → 바깥쪽):
# RepetitionGuardWrapper, 그다음 ContextLimitGuardWrapper.
```

`main_llm_max_tokens`는 환경 변수 `MAIN_LLM_MAX_TOKEN`에서 읽습니다(`models/LLMs/main_llm.py`). 따라서 메인 에이전트의 요약 트리거는 메인 모델 컨텍스트 윈도우의 80% 지점에 놓입니다(`COMPRESSION_TRIGGER_RATIO = 0.80`).

> **참고:** `OutputRepetitionGuard`는 메인 에이전트의 미들웨어로 **등록되어 있습니다**(호출별 인터셉트). 또한 컴파일된 그래프는 스트림 수준 감지를 위해 `RepetitionGuardWrapper`로 추가 래핑됩니다 — [OutputRepetitionGuard와 RepetitionGuardWrapper](#outputrepetitionguard와-repetitionguardwrapper) 참조.

### 워커 / 서브에이전트 파이프라인 (`agent/tools/subagent/spawn/core.py`)

```python
middleware = [
    LLMRetryMiddleware(),
    Summarization(
        model=auxiliary_llm,
        main_llm_context_window=main_llm_max_tokens,
        trigger=[
            ("messages", 40),
            ("tokens", int(main_llm_max_tokens * COMPRESSION_TRIGGER_RATIO)),
        ],
    ),
    IterationBudget(executor ? 150 : 120),
    ChildTokenBudget(),
    ToolGuardrails(),
    ToolResourceLockMiddleware(),
    MediaBudgetProjectionMiddleware(),
    ContextEvictionMiddleware(),
    OutputRepetitionGuard(),
    MaxTokensBoostMiddleware(),
    ToolCallNormalize(),
    HeartbeatStaleness(),
    # 무효 도구 호출 구제: 여기서도 최내곽 wrap(자식의 유일한 호출이 JSON 파싱에
    # 실패하면 예전에는 나레이션으로 이 호출이 끝났음). ainvoke이므로
    # 재전송은 callbacks를 제거하지 않습니다.
    InvalidToolCallRepairMiddleware(),
    MessagePersistenceMiddleware(),
    TerminalGate(code_intel_available=True),
]
# 자식 그래프도 같은 방식으로 래핑:
child_agent = RepetitionGuardWrapper(child_graph, phantom_stream_guard=True)
```

메인 에이전트와의 차이:

- 요약 트리거가 토큰 전용이 아니라 메시지 수(40) **또는** 토큰 수(컨텍스트 윈도우의 80%).
- 역할별로 좁힌 반복 예산: executor 150, 그 외 worker 120 (메인 210).
- `system_prompt_injection`(`@dynamic_prompt`), `MultimodalProcessor`, `HumanInTheLoop`, `PathGuard`, `TaskIntentMiddleware`, `WorkspaceNoticeMiddleware`, `PlanContinuationEnforcer` 없음.
- `LLMRetryMiddleware`는 자식 체인에도 실행됩니다(폴백 체인 없음). 분류 가능한 전송/공급자 예외는 자식 run 전체를 중단하고 결과를 잃는 대신 재시도됩니다.
- `StructuredOutputInjectMiddleware`는 자식 체인 전용(위치 0, 최외곽 wrap)입니다: 자식의 매 모델 호출에서 병합된 스텝 schema + handoff/result `response_format`을 유지합니다(해당 레퍼런스 절 참조).
- `MessagePersistenceMiddleware`는 자식 체인에도 등록됩니다(`TerminalGate` 앞, 바인딩 위치 16으로 메인 체인의 상대 순서와 동일): 자식 트랜스크립트도 메인 체인처럼 MesMemory에 영속화됩니다. 자식 세션을 삭제하는 정리 작업에서 `delete_subagent_session_for_cleanup`은 해당 세션의 MesMemory 행(메시지, FTS 엔트리, 워터마크, 임베딩, leaf, 압축 체크포인트, 락, epoch, 이벤트)을 함께 삭제합니다.
- 자식 체인도 `ContextEvictionMiddleware`를 메인 체인과 **같은 설정**으로 등록합니다: 20 000자를 넘는 도구 결과는 자식 자신의 `SESSIONS_DIR/<session_id>/evicted/`에 기록되고 `read_file` 결과도 슬라이스됩니다. 인간 메시지 축출은 `origin="user"`만 일치합니다: 자식의 초기 작업 메시지는 이 표식을 가지며(크기 임계값 적용), 연속/드리프트 메시지는 갖지 않습니다.
- `OutputRepetitionGuard`는 여기서 실제 미들웨어로 동작.
- `MaxTokensBoostMiddleware`는 비스트리밍 경로를 탑니다. 자식은
  `ainvoke`로 실행되므로 자식 세션 id에는 `is_stream_turn` 플래그가 절대 설정되지 않습니다.
- `InvalidToolCallRepairMiddleware`는 자식 체인에서도 동작합니다(메인 체인과 마찬가지로 최내곽).
  같은 이유로 비스트리밍 경로를 탑니다: 자식 세션의 `is_stream_turn`은 설정되지 않으므로
  재전송은 callbacks를 제거하지 않습니다.
- 자식 세션이 끝나면 spawn 코드가 `finally` 블록에서 `state_register_mem`으로부터 `OutputRepetitionGuard`의 6개 상태 키(`SESSION_STATE_KEYS`)를 삭제합니다.

### 턴별 실제 실행 순서 (메인 에이전트)

| 페이즈                              | 순서                                                                                                                                                                                                                                                                                                                                                                       |
| ----------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `before_agent` (리스트 순서)        | MultimodalProcessor → IterationBudget → ToolGuardrails → OutputRepetitionGuard → HeartbeatStaleness → HumanInTheLoop → Summarization                                                                                                                                                                                                                                       |
| `before_model`(목록 순서)           | ContextEvictionMiddleware(P1-9: 마지막 거대 HumanMessage 태깅. `before_agent` 체인이 먼저 실행되어 미디어 힌트가 이미 텍스트에 병합됨) → ToolCallNormalize → SubagentCompletionDrainMiddleware → TaskIntentMiddleware (두 주입기 모두 새니타이즈 재작성 뒤에 위치하므로 주입 턴에도 메시지가 벗겨지지 않음)                                                                |
| `wrap_model_call` (최외곽 → 최내곽) | system_prompt_injection → MultimodalProcessor → IterationBudget → MediaBudgetProjectionMiddleware → ContextEvictionMiddleware → OutputRepetitionGuard → MaxTokensBoostMiddleware → HeartbeatStaleness → LLMRetryMiddleware → Summarization → InvalidToolCallRepairMiddleware (InvalidToolCallRepairMiddleware가 LLM에 가장 가까움. Summarization은 LLMRetry가 바깥에서 그 T4/T5 복구 링을 감싸고 MaxTokensBoost 안쪽에 위치하여 진짜 잘림만 목격함)                 |
| `after_model` (역순)                | MessagePersistenceMiddleware → HumanInTheLoop (영속화가 먼저: 이 후크를 구현하는 마지막 미들웨어이며 스스로 fail-open이므로, HITL의 거부 재작성도 `GraphInterrupt`도 플러시를 건너뛸 수 없음)                                                                                                                                                                              |
| `wrap_tool_call` (최외곽 → 최내곽)  | ToolGuardrails → ToolResourceLockMiddleware → ContextEvictionMiddleware → PathGuard → HeartbeatStaleness → HumanInTheLoop → MessagePersistenceMiddleware (최내곽, 도구에 가장 가까움: 반환된 `ToolMessage`를 플러시. HITL의 interrupt/거부 단락은 이를 우회하며, 그 거부들은 다음 모델 경계에서 영속화됨. 퇴거는 영속화 바깥에 있어 원문이 먼저 플러시되고 미리보기만 state로 진행됨) |
| `after_agent` (역순)                | HeartbeatStaleness → MultimodalProcessor → PlanContinuationEnforcer (HeartbeatStaleness가 마지막에 등록된 `after_agent` 구현자라 가장 먼저 실행되고, 가장 먼저 등록된 enforcer가 마지막에 실행되어 끝난 턴을 봄)                                                                                                                                                           |

해당 페이즈의 후크를 구현한 미들웨어만 행에 표시합니다.

---

## 미들웨어 레퍼런스

### system_prompt_injection

**모듈:** `agent/middlewares/system_prompt/core.py` · **미들웨어:** `system_prompt_injection` (LangChain `@dynamic_prompt`가 생성하는 `AgentMiddleware` 인스턴스)
**후크:** `wrap_model_call` / `awrap_model_call`

리스트의 두 번째, `PlanContinuationEnforcer`(모델 호출 래핑을 구현하지 않음) 바로 뒤에 위치하여 최외곽 **래핑** 계층입니다. 데코레이터가 생성하는 클래스는 `wrap_model_call`과 `awrap_model_call`을 모두 등록합니다(피장식 함수는 동기이며 비동기 래퍼에서도 호출됩니다).

**시스템 프롬프트 주입**

1. `require_session_id`로 `session_id`를 해석합니다 —— 누락/공백이면 `RuntimeError("Not pass session_id")`.
2. `state_register_mem`의 `system_prompt`를 조회합니다.
3. 없으면 `state_register_db`로 폴백하고, 그래도 없으면 `workspace.prompt_builder.build_system_prompt(session_id)`로 재구축한 뒤 **db + mem에 이중 기록**합니다.
4. same-content skip: `@dynamic_prompt`가 생성한 래퍼는 _무조건_ `request.override(system_message=...)`를 호출합니다. 요청에 이미 동일한 내용의 `SystemMessage`가 있으면 피장식 함수는 **그 동일한 message 객체**를 반환하므로 override가 같은 바이트를 다시 적용합니다 —— 모델이 보는 프리픽스는 바이트 단위로 동일하게 유지되어(프로바이더 프리픽스 캐시에 유리) 내용이 실제로 바뀌거나(또는 첫 호출이라 `request.system_message is None`)일 때만 새 `SystemMessage`를 반환합니다.

> `system_prompt` mem 키는 압축 파이프라인과의 계약입니다: `Summarization`이 토큰 추정(`_estimate_system_prompt_tokens`)에 읽고 압축 후 (mem + db에) 다시 씁니다 —— 그래서 캐시 미스 시 항상 이중 기록합니다.

**영속화는 더 이상 압축 파이프라인에 속하지 않습니다.** `MessagePersistenceMiddleware`가 각 모델 경계마다 새 메시지를 MesMemory로 플러시합니다(아래 섹션 참고); 메모리 리뷰 / 스킬 리뷰 백그라운드 작업는 여전히 `Summarization`이 compact 접점에서 스케줄합니다. `system_prompt_injection`는 어떤 라이프사이클 후크(`before_agent` / `after_agent` / `before_model` / `after_model`)도 오버라이드하지 않습니다; 역할은 시스템 프롬프트 래핑뿐입니다.

> 이 문서의 이전 버전은 지식 그래프 유지관리(`after_turn`)와 `MemoryCache`를 언급했습니다. **현재 코드에는 둘 다 존재하지 않습니다.** 시스템 프롬프트는 상태 레지스터와 `build_system_prompt()`에서 공급되며, 미들웨어 계층 어디에도 지식 그래프 호출은 없습니다.

### WorkspaceNoticeMiddleware

**모듈:** `agent/middlewares/workspace_notice/core.py` · **클래스:** `WorkspaceNoticeMiddleware(AgentMiddleware)`
**훅:** `before_agent` / `abefore_agent` — `before_agent` 노드는 턴마다 한 번, 모든 `before_model` 훅보다 먼저 실행된다

`system_prompt_injection` 바로 뒤에 등록된다. 프롬프트는 **현재** 작업 디렉터리를 렌더링하고, 이 계층이 디렉터리가 이동했거나 그 위에서 체크아웃된 git 브랜치/HEAD가 바뀌었음을 에이전트에게 알린다. 이것이 없으면 프로젝트 디렉터리를 바꾼 뒤 도착한 요청이 옛 트리를 기준으로 처리되고, 브랜치를 바꾼 뒤 도착한 요청은 더 이상 작업 트리에 없는 리비전의 파일을 편집하게 된다.

1. 유효 루트(`runtime.session.project_dir.current_project_dir` — 세션 바인딩, 없으면 프로세스 기본값)를 읽고 `StateKey.PROJECT_DIR_ANNOUNCED`(에이전트에게 마지막으로 알린 루트)와 비교한다.
2. 그 루트의 git 브랜치 + HEAD(`runtime.session.git_head.read_git_head`, 경계가 있는 `git rev-parse` 한 번, `<branch>@<short-hash>`)를 읽고 `StateKey.GIT_HEAD_ANNOUNCED`와 비교한다. `None`(저장소가 아님, git 실행 파일 없음, 읽기 실패)은 알릴 것이 없고 기준선도 진행하지 않음을 뜻한다.
3. 세션의 첫 턴(기준선 없음): 각각을 조용히 기록한다 — 일어나지 않은 변경에는 알림이 필요 없다.
4. 종류별로 다르면: 알림 `HumanMessage` **하나**를 만들어 그 턴의 `HumanMessage` **바로 앞**에 삽입하고 그 기준선을 갱신한다. 디렉터리 전환은 같은 턴에서 git 토큰도 재기준화하며, 알림 문구는 "작업 디렉터리가 X로 이동했고 그 저장소는 Y에 있다"가 된다 — 옛 토큰은 다른 저장소의 것이기 때문이다. 바인딩 해제는 일반 전환이 아니라 "프로젝트 디렉터리 미바인딩" 문구를 사용해, 파일을 건드리기 전에 어느 프로젝트에서 작업할지 사용자에게 묻게 한다. `messages` 리듀서는 추가만 하므로 갱신은 목록 전체 재작성(`RemoveMessage(REMOVE_ALL_MESSAGES)` + 재작성된 목록)이다.

병합은 구조적으로 보장된다 — 의미 있는 것은 전송 시점의 비교뿐이다: 두 메시지 사이에 몇 번을 바꾸든 종류별로 알림은 하나이고 최종 상태를 가리키며, 원래 상태로 돌아오면 알림이 없고, 기준선은 턴이 실제로 시작될 때만 전진한다. 두 값 모두 두 상태 레지스터에 기록되고(`record_announced_project_dir` / `record_announced_git_head`) `prime_mem_from_store()` / `prime_git_head_from_store()`가 시작 시 다시 워밍하므로, 재시작으로 인해 에이전트가 알아야 할 변경이 조용히 재기준화되지 않는다.

알림은 주입 캐리어의 역할인 `HumanMessage`이며 `metadata={"origin": "project_dir", "internal": True, "provenance": "workspace_notice"}`를 가진다(브랜치 알림의 origin은 `git_head`). 영속화 계층이 그 origin을 인간 행에 유지하므로 채팅은 사용자 말풍선이 아니라 중립 시스템 카드(라벨 **작업 디렉터리** / **Git 브랜치**, 폴더·브랜치 글리프)로 렌더링한다 — `client/app/composables/use-chat-turn-groups.ts::isBackgroundTask`는 비 `user` origin을 USER 행과 AI 행(알림이 아직 `AIMessage`였던 시절의 옛 형태) 모두 캐리어로 취급한다.

알림은 역할상 인간 메시지지만 사용자가 쓴 것이 아니므로, 인간 메시지를 순회하는 모든 스캐너가 `pub.func.message.workspace_notice.is_workspace_notice`로 이를 건너뛴다: `split_into_turns`(알림은 턴 경계가 아니므로 압축의 턴 예산에 영향이 없다), HITL의 `_is_headless_turn`(끝의 알림이 턴을 무인으로 만들면 안 된다), 그리고 요약 직렬화기(`[System notice]` / `system`으로 표시하고 `[User]`로는 절대 표시하지 않는다).

실제 `HumanMessage`는 **마지막** 위치를 유지한다: `TaskIntentMiddleware`는 마지막 인간 메시지가 끝에 있을 때만 유도를 주입하고, `ContextEvictionMiddleware`는 끝의 인간 메시지에 태그를 붙인다. 인간 메시지가 없는 기록(재개 턴 / 캐리어 턴)은 알림을 덧붙인다. 실패 개방: 예외는 로그만 남기고 훅은 `None`을 반환한다.

### PlanModeToolGate

**모듈:** `agent/middlewares/plan_mode_gate/core.py` · **클래스:** `PlanModeToolGate(AgentMiddleware)`
**훅:** `wrap_model_call` / `awrap_model_call` + `wrap_tool_call` / `awrap_tool_call`

계획 모드의 읽기 전용 도구 면을 적용합니다. `StateKey.PLAN_STATUS`가 `planning`/`needs_replan`인 동안(Plan-Then-Execute, `agent/tools/plan_mode/`) `wrap_model_call`은 `request.tools`를 `PLAN_MODE["allowed_tools"]`(항상 도달 가능해야 하는 `enter_plan_mode` / `exit_plan_mode` 포함)로 좁히고, `wrap_tool_call`은 그래도 호출되는 쓰기 도구(오래된 체크포인트의 잔여 호출이나 모델이 지어낸 이름)를 "Plan mode is active"로 거부합니다.

이 게이트는 계획이 열려 있는 동안에만 작동하며, 그 밖의 세션은 프로세스 전체 도구 목록을 봅니다. **도구 세트와 미들웨어 체인은 사용자 설정이 아닙니다**: 모든 내장 도구는 항상 사용 가능하고(프리셋 패널의 도구 탭 제거) 등록된 모든 항목은 항상 실행됩니다(미들웨어 탭 제거). 참조할 세션별 스위치가 없습니다. 실패 개방: 계획 상태를 읽을 수 없거나 기능 설정이 없으면 "유휴 / 게이트 없음"으로 간주합니다.

### MultimodalProcessor

**모듈:** `agent/middlewares/media_pipeline/core.py` · **클래스:** `MultimodalProcessor(AgentMiddleware)`
**후크:** `before_agent` / `abefore_agent`, `wrap_model_call` / `awrap_model_call`, `after_agent` / `aafter_agent`

`before_agent`는 내용이 멀티모달 리스트인 **마지막** `HumanMessage`를 처리합니다:

- **텍스트** 항목은 그대로 통과(최대 1개).
- **`image_url`**: 원격 `http(s)` URL은 그대로 유지. `data:` / base64 페이로드는 디코딩되어 PIL로 `src/<session_id>/mutil_temp/<타임스탬프><확장자>`에 저장됩니다(확장자는 `_IMAGE_MAGIC` 매직바이트로 추정), 내용 주소 기반 영구 복사본이 `artifacts/`에도 생성됩니다(SHA-256 이름, 동일 바이트 중복 제거, `artifact_store_enabled=false`이면 기존 `media/` 복사본).
- **`audio_url`**: 임시 파일로 다운로드(30초 타임아웃). **`audio_bytes` / `video_url` / `video_bytes`**: 동일하게 디코딩·저장(`_AUDIO_MAGIC` / `_VIDEO_MAGIC`).
- **크기 상한**: 디스크에 쓰기 전에 크기를 검증하여 `max_media_bytes`(20 MiB, DeepAgents CLI 하드 리밋과 일치)를 초과하는 페이로드는 건너뜁니다 — 디스크에 쓰지 않고 경로로도 기록되지 않으며, warning에 실제 바이트 수를 기록하고 알림은 `MediaPaths.skipped`에 담겨 프로세서가 `[Uploaded media] ... was skipped` 한 줄로 메시지 텍스트 블록에 덧붙입니다. 원격 URL은 `Content-Length`가 있으면 그것으로, 없으면 상한이 걸린 스트리밍 읽기로 판정하므로 잘못된 헤더가 초과 쓰기를 강제할 수 없습니다. 정확히 상한과 같은 페이로드는 허용되며, 0바이트 / 잘못된 페이로드는 기존 실패 경로를 유지합니다.
- `main_llm_native_multimodal` 설정이 경로를 결정합니다: `"true"`는 미디어 블록을 모델에 그대로 전달하고, `"false"`는 항상 스킬 경로를 사용하며, `"auto"`는 미디어 종류(vision / audio / video)별로 프로세스 수준 능력 캐시(키: `"{provider}/{model_name}"`)를 조회해 판단합니다.
- `"auto"`에서는: **모든** 재적 미디어 종류가 `"unsupported"`로 캐시되면 메시지 전체가 스킬 경로로 갑니다. **혼합** 메시지(일부 supported, 일부 unsupported)는 네이티브 블록을 유지하고 요청 단위 스크럽이 지원되지 않는 블록만 교체합니다. 미검증(`"auto"`) 종류는 블록을 유지하고 턴 단위 네이티브 시도 플래그(`_multimodal_trying_native` / `_multimodal_native_model`)를 기록합니다. `"[Uploaded media]"` 지시 블록은 스킬 경로에서만 덧붙여, `skill_view` 도구인 `image_to_text` / `speech_to_text` / `video_text_to_text`로 파일을 확인하도록 모델에 지시합니다.
- 모델이 `multimodal_not_supported`로 분류되는 거부를 반환하면 `LLMRetryMiddleware`가 메시지에 실제로 존재하는 미디어 종류를 `"unsupported"`로 기록하고 요청을 스킬 경로로 다시 씁니다. 같은 프로세스의 이후 세션과 턴은 네이티브 시도를 건너뜁니다. 거부는 **실제로 서빙한** 모델에 기록됩니다: 호출이 폴백 후보로 재바인딩된 경우 `LLMRetryMiddleware`가 캐시를 쓰기 전에 `_multimodal_native_model`을 그 후보로 다시 씁니다(해당 섹션 참조).
- **사일런트 열화 감지**(`main_llm_silent_degradation_detection`, 기본 켜짐): 네이티브 시도가 **성공**했는데 응답이 스스로 미디어를 인지할 수 없다고 밝히거나 사용자에게 첨부 설명을 요청하면, `LLMRetryMiddleware`가 요청에 존재하는 모든 미디어 종류를 실제 서빙한 모델에 대해 `"unsupported"`로 캐시하여 이후 턴이 실패할 네이티브 시도를 건너뜁니다. 검출기(`media_pipeline/degradation.py::detect_media_blindness`)는 EN/ZH/JA/KO를 지원하는 고정밀 정규식으로, 실명/설명 요청 구문 근처에 미디어 단어가 있을 때만 일치합니다. "응답이 미디어를 언급하지 않는다"는 문자적 휴리스틱은 의도적으로 채택하지 않았습니다 — 유능한 모델은 미디어 키워드 없이도 이미지를 설명할 수 있고, 오탐은 느린 스킬 경로를 영구화하기 때문입니다.
- 영속화된 이미지 참조(`sherry-artifact://<session_id>/<name>` 또는 기존 media 경로)와 오디오·비디오 경로는 `additional_kwargs["images"]` / `["audios"]` / `["videos"]`에 저장되고, 이후 MesMemory에 기록되어 히스토리 렌더링에 사용됩니다.
- 히스토리 미디어 투영은 `MediaBudgetProjectionMiddleware`로 이동했습니다(main과 child 두 체인 모두 등록): 이 프로세서는 업로드/영속화/능력 스크럽 절반만 유지하고, 공유 예산 계층이 모든 model request에서 히스토리 미디어를 투영합니다.

`wrap_model_call` / `awrap_model_call`은 **모든 모델 요청**에서(`"auto"` 모드에서만) 실행되어 요청 복사본을 스크럽합니다: 종류가 `"unsupported"`로 캐시된 미디어 블록은 제거된 미디어, 디스크 경로, 대응 스킬(`image_to_text` / `speech_to_text` / `video_text_to_text`)을 명시한 텍스트 자리표시자로 교체됩니다. supported 및 미검증 블록은 그대로 통과합니다. 재작성은 `request.override(messages=...)`로 이루어지며 state / checkpointer / MesMemory는 전혀 건드리지 않고, 스크럽할 것이 없으면 원래 요청 객체를 그대로 반환합니다. 능력 조회는 환경 메인 모델 키(`get_model_key()`)를 사용합니다: 이 계층은 `LLMRetryMiddleware` 바깥을 감싸므로 체인 안쪽에서 재바인딩된 스티키 폴백 후보를 관측할 수 없습니다. 그 후보의 거부는 `multimodal_not_supported` → 스킬 경로 재작성이 여전히 담당하며, 캐시를 쓰기 전에 실제 서빙한 후보를 `_multimodal_native_model`에 기록합니다.

`after_agent`는 `mutil_temp`를 청소합니다: 파일명 본체가 순수 숫자 타임스탬프가 아니거나 7일보다 오래된 파일을 삭제합니다.

### MediaBudgetProjectionMiddleware

**모듈:** `agent/middlewares/media_pipeline/budget_projection.py` · **클래스:** `MediaBudgetProjectionMiddleware(AgentMiddleware)`
**훅:** `wrap_model_call` / `awrap_model_call`

main과 child 두 체인 모두에서 히스토리 미디어를 `history_media_budget_bytes`(75 MiB)에 대해 최신순으로 유지합니다. `image_url` / `audio_url` / `video_url` data URL 페이로드를 측정하고 최신 실제 사용자 메시지의 미디어를 보호하며, 들어가지 않는 블록만 유형 이름이 붙은 텍스트 자리표시자로 교체합니다. 원격 URL은 비용이 0이라 유지되고, 예산 `0`은 비보호 블록을 모두 제거합니다(명시적 skill 경로는 최신 사용자 미디어도 제거). 체크포인트는 절대 변경되지 않습니다. `required_in=_BOTH`: `MultimodalProcessor`가 main 전용이어도 하위 에이전트가 여러 이미지를 읽어도 히스토리 미디어가 무한히 쌓이지 않습니다.

### IterationBudget

**모듈:** `agent/middlewares/iteration_budget/core.py` · **클래스:** `IterationBudget(AgentMiddleware)`
**후크:** `before_agent` / `abefore_agent`, `wrap_model_call` / `awrap_model_call`

한 턴 안의 **모델 호출 횟수**에 대한 하드 상한. 도구 호출 쌍은 총 1회만 소모합니다(호출을 담은 `AIMessage`를 만든 모델 호출). 그 `ToolMessage` 결과는 무료입니다. `HumanMessage` / `SystemMessage` / 주입된 system-reminder 자체는 소모하지 않으며, 뒤따르는 모델 호출만 소모합니다. 생성자: `__init__(max_iterations: int = 120, *, floor: int = 1)`. 메인 에이전트는 `IterationBudget(210, floor=210)`, executor 서브에이전트는 `IterationBudget(150, floor=120)`, 그 외 워커 에이전트는 `IterationBudget(120, floor=120)`을 등록합니다.

- `before_agent`는 일반 턴에서 `iteration_budget = max_iterations`, `iteration_budget_used = 0`을 리셋합니다. `CONTINUATION_TURN`이 설정된 경우(goal-loop CONTINUE/DRIFTED 또는 steer) 누적된 `iteration_budget_used`와 부스트된 `iteration_budget`을 유지하고 플래그를 지웁니다.
- **연속 부스트(`try_continuation_boost`)**: goal-loop 연속은 `CONTINUATION_TURN`을 설정하고, 남은 예산이 `<= original_cap * 0.50`이면 상한을 3회 감소 시리즈(base, ceil(2/3 base), ceil(1/3 base), 최대 1.5x: explore 120->180, executor 150->225)로 확장합니다. `CONTINUATION_BOOST_COUNT`는 실제 부스트 시에만 증가하며, 연속된 긴 결과의 유사도가 >80%이면 부스트를 거부합니다. 부스트 없이 `used >= cap`이면 루프는 `BUDGET_EXHAUSTED`와 `goal_loop_budget_exhausted_no_boost`로 종결됩니다. 기존 `RUN_ITER_CAP` / `RUN_ITER_USED` 키는 제거되었습니다.
- `wrap_model_call`은 모델 호출당 1 소모. 예산이 소진되면 **모델을 호출하지 않고** 종단 `AIMessage`를 반환합니다.
- `wrap_tool_call` 후크는 **없습니다**. 도구를 요청한 `AIMessage` 뒤에 예산이 소진되어도 그 도구 호출과 결과는 끝까지 실행되며(쌍을 깨지 않음), **다음** 모델 호출이 종단 `AIMessage`를 반환합니다.

### StructuredOutputInjectMiddleware

**모듈:** `agent/middlewares/structured_output_inject/core.py` · **클래스:** `StructuredOutputInjectMiddleware(AgentMiddleware)`
**후크:** `wrap_model_call` / `awrap_model_call`

자식 체인 전용(바인딩 0, 최외곽 wrap; 메인 체인에는 없음). 자식의 매 모델 호출에서 `StateKey.STEP_OUTPUT_SCHEMA`로 현재 스텝의 업무 schema를 읽고(메모리 → DB 순; run 시작/해제 때 subagent lifecycle이 쓰고 지움), `inject_handoff_and_result_into_schema`로 handoff/result 엔벨로프와 병합하여 요청이 그 병합 `response_format`을 쓰도록 보장합니다. 요청이 이미 schema가 병합 엔벨로프와 같은 LangChain 구조화 출력 전략을 가지면 요청을 그대로 반환해 `ToolStrategy`가 `create_agent` 시점에 선언한 도구 정체성을 보존합니다. 다른 기존 전략도 미선언 도구를 강제하지 않도록 그대로 둡니다. `inject_response_format=False`(level 1/2 JSON-mode 경로)에서는 no-op이며 사후 병합 schema 검증이 담당합니다. 잘못된 요청은 페일오픈합니다.

### ToolGuardrails

**모듈:** `agent/middlewares/tool_guardrails/core.py` · **클래스:** `ToolGuardrails(AgentMiddleware)`
**후크:** `before_agent` / `abefore_agent`, `wrap_tool_call` / `awrap_tool_call`

다음 실패 병리를 감지하고 4단계 에스컬레이션 `ALLOW → WARN → BLOCK → HALT`(`GuardrailAction` 열거형)으로 대응합니다:

| 병리                | 트리거                                                                                   | WARN 이후                          | BLOCK 이후                         | hard-stop 모드 |
| ------------------- | ---------------------------------------------------------------------------------------- | ---------------------------------- | ---------------------------------- | -------------- |
| 완전한 실패 반복    | 동일 도구 + 동일 인자(인자 JSON을 `sort_keys`한 MD5)의 실패                              | 2 (`exact_failure_warn_after`)     | 5 (`exact_failure_block_after`)    | 5에서 HALT     |
| 동일 도구 실패 누적 | 동일 도구가 **다른** 인자로 반복 실패                                                    | 3 (`same_tool_failure_warn_after`) | 8 (`same_tool_failure_halt_after`) | 8에서 HALT     |
| 멱등 무진행         | 동일한 멱등 도구(메타데이터 `idempotent: true`)가 그 턴에서 이미 반환한 결과 해시를 반환 | 2 (`no_progress_warn_after`)       | 5 (`no_progress_block_after`)      | 5에서 HALT     |
| 핑퐁                | 두 도구 사이의 끊김 없는 A → B → A → B 왕복으로, 연속된 두 호출이 모두 무진행            | 4 (`ping_pong_warn_after`)         | 6 (`ping_pong_block_after`)        | 6에서 HALT     |
| 인자 갱신           | 같은 멱등 도구가 결과가 변하지 않는 인자 변형을 순환                                     | 3개 변형 (`arg_churn_warn_after`)  | 5개 변형 (`arg_churn_block_after`) | 5에서 HALT     |
| 시그니처 연속(상태 무관) | 같은 도구 + 같은 인자 해시의 연속 호출. 결과 상태와 무관(terminal은 metadata로 5 선언) | 3 (`streak_warn_after`) | 경고 예산 소진 후 해당 정확한 시그니처 차단 | hard-stop 모드에서 HALT |
| 결과 반복           | 비멱등 도구가 인자가 다른 연속 호출에서 바이트 단위로 동일한 결과를 반환              | 3 (`result_repetition_warn_after`) | 6 (`result_repetition_block_after`) | 6에서 HALT     |

- `before_agent`는 턴 단위 가드 상태를 리셋합니다(`state_register_mem`의 키 `tool_guardrail_state`) — 엄격히 턴 범위이므로 새 턴은 깨끗하게 시작합니다.
- `wrap_tool_call`은 차단된 도구와 정지 상태를 사전 점검(실행하지 않고 오류 `ToolMessage` 반환)한 뒤 도구를 실행하고 결과를 평가합니다:
  - `warn`은 `ToolMessage`에 경고를 덧붙임;
  - `block`은 도구를 `blocked_tools`에 기록;
  - `halt`는 턴의 나머지 기간에 대한 스티키 정지를 설정(`halt_decision`).
- **복구 모드** (`recovery_mode_enabled=True` 기본값): 첫 BLOCK은 턴을 벽돌로 만들지 않습니다. 턴은 복구 상태로 들어가고, _precheck_ 경로가 차단된 도구를 풀어주어 재시도가 새로 평가됩니다. 이후 BLOCK마다 위반 카운터가 증가하고, 카운터가 `recovery_max_violations`(기본 1)를 초과하면 HALT로 격상됩니다 — 즉석 벽이 아니라 관리되는 재시도 창입니다.
- **무진행이란 곧 정체(stagnation, `is_stagnant`)**입니다: 성공한 멱등 호출은 **동일 도구**가 그 턴에서 이미 같은 `result_hash`를 반환한 경우에만 무진행으로 판정됩니다. 결과가 바뀌면 진전입니다. **핑퐁 쌍**은 인접 호출의 두 도구 이름을 해시하고, _연속된 두_ 호출이 모두 정체일 때만 누적됩니다. 에러가 하나라도 있거나, 결과가 변화(비정체)하거나, 성공한 비멱등(변이) 호출이 하나라도 있으면 누적된 모든 쌍 연속 기록이 0으로 돌아갑니다. 멱등 도구의 결과 변화 역시 인자 갱신으로 세지 않으며, 비멱등 도구의 성공은 인자 갱신 상태를 완전히 비웁니다.
- **테스트 파일 읽기 예외:** 테스트 경로(`tests/` 세그먼트, `test_*.py`, `*_test.py`)를 대상으로 하는 `read_file`은 인수 검증 피드백이지 무의미한 탐색이 아닙니다. 시그니처 연속을 진행시키지 않고 no-progress/페어 경로에서도 제외됩니다. 예외는 `read_file`뿐이며, terminal/search와 소스 읽기는 정상적으로 계산합니다.
- `ToolCallGuardrailConfig` 기본값: `warnings_enabled=True`, `hard_stop_enabled=False`, `recovery_mode_enabled=True`, `recovery_max_violations=1` — `hard_stop_enabled=True`이면 모든 _차단_ 임계값이 HALT로 변환되고(이전의 엄격한 벽), `recovery_mode_enabled=False`이면 즉시 차단 동작으로 돌아갑니다.

▶️ 전체 문서: [wiki/loop-prevention/README.md](../../wiki/loop-prevention/README.md) · [中文](../../wiki/loop-prevention/README.zh.md) · [한국어](../../wiki/loop-prevention/README.ko.md) · [日本語](../../wiki/loop-prevention/README.ja.md)

### ToolCallNormalize

**모듈:** `agent/middlewares/tool_call_normalize/core.py` · **클래스:** `ToolCallNormalize(AgentMiddleware)`
**후크:** `before_model` / `abefore_model` 전용

컨텍스트 트리밍 후의 tool-call / tool-result 페어링을 복구하여 프로바이더의 "Message ordering conflict" 오류를 방지합니다. 처리는 `pub.func.sanitize_tool_use_result_pairing(state["messages"])`(`pub/func/transcript_repair.py`에 정의)로 위임되며, 다음을 수행합니다:

- `tool_call_id` 기준으로 `ToolMessage` 중복 제거;
- 빈 `ToolMessage` 제거;
- 누락된 결과에 대한 플레이스홀더 `ToolMessage`("tool result missing after context trim.") 삽입;
- 오류 상태 `AIMessage`의 `invalid_tool_calls`를 클리어하여 OpenAI tool_calls로 직렬화되지 않도록 함.

변경이 없으면 후크는 `None`을 반환합니다 —— 상태 기록도 메시지 재구축도 없으며, 모델이 보는 프리픽스는 그대로 유지됩니다. 실제로 복구했을 때만 메시지 전체 교체를 반환합니다: `[RemoveMessage(id=REMOVE_ALL_MESSAGES), *repaired]`. 참고로 프리픽스 캐시의 판정 기준은 **모델로 전송되는 직렬화된 내용**이며, Python 객체 동일성이 아닙니다. 변경 없는 재구축을 건너뛰면 무의미한 checkpointer 상태 기록을 없애고 재구축 경로로 인한 내용 드리프트를 원천 차단합니다.

### PathGuard

**모듈:** `agent/middlewares/path_guard/core.py` · **클래스:** `PathGuard(AgentMiddleware)`
**후크:** `wrap_tool_call` / `awrap_tool_call` 전용

각 도구의 `resolve_project_path()` / `resolve_external_path()` 패턴에 대한 심층 방어입니다. 자체 경로 검사를 잊은 도구도 트래버설이나 하드 거부 경로를 읽도록 유도될 수 없습니다. 메인 에이전트에서 `ToolCallNormalize` 바로 뒤에 등록되며, 리스트 순서가 wrap 후크의 바깥 순서이므로 `ToolGuardrails` **안쪽**에서 실행됩니다(`ToolGuardrails` → `ContextEvictionMiddleware` → `PathGuard` → 도구). 거부는 일반 오류 `ToolMessage`로 ToolGuardrails에 평가되어 다른 도구 실패와 동일하게 취급됩니다. worker 파이프라인에는 등록하지 않습니다: 자식 도구는 자체 게이트를 유지하고, 서브에이전트의 외부 접근은 어차피 강제 거부입니다.

스크리닝은 의도적으로 보수적입니다:

- 인자 이름 `file_path` / `path` / `directory` / `dir`의 문자열 값만 검사하며, `scheme://` 형태의 URL은 건너뛰므로 비경로 의미론을 오독하지 않습니다;
- `..` 트래버설 컴포넌트(URL 디코드·백슬래시 정규화 완료 —— 공용 `has_traversal_component`)는 거부합니다;
- `resolve_project_path()`가 받아들이는 값은 그대로 통과합니다;
- `ROOT_DIR` 밖으로 해석되는 값은 하드 거부 바닥(YOLO 거부 목록 / `/etc/passwd`, `/etc/shadow`, `/etc/sudoers`)에 걸리지 않는 한 통과합니다;
- 그 밖의 외부 경로는 도구 자체의 `resolve_external_path()` HITL 흐름에 맡깁니다 —— 미들웨어는 승인도, 인자 재작성도, 인터럽트도 하지 않습니다. 도구가 실행 시 같은 게이트를 다시 돌기 때문에 여기서 개입하면 결정이 두 번 내려집니다;
- 셸 명령 문자열(`terminal` `commands` / `python_repl` `query`)은 별도 정적 스크리닝을 받습니다: 하드 거부 바닥과 sherry 자체 읽기/쓰기 허용 목록에 대조하며, 명령을 `&&` / `||` / `;` / 줄바꿈으로 분할하고 리터럴 `cd` 대상을 세그먼트별로 유효 루트에 반영하며, 상대 대상은 그 루트 기준으로 해석합니다(세션에 프로젝트 바인딩이 없으면 `resolve_default_project_dir()`, 즉 `SHERRY_PROJECT_DIR`이 기본값).

거부 시 도구를 실행하지 않고 구조화된 오류 `ToolMessage`(`status="error"`, 원래 `tool_call_id` / 도구 이름 유지)를 반환합니다. 외부 경로 세부 사항: [wiki/sandbox/isolation/README.ko.md §5](../../wiki/sandbox/isolation/README.ko.md#5-외부-파일-경로-게이트파일-도구).

### SubagentCompletionDrainMiddleware

**모듈:** `agent/middlewares/subagent_completion_drain/core.py` · **클래스:** `SubagentCompletionDrainMiddleware(AgentMiddleware)`
**후크:** `before_model` / `abefore_model` 전용

메인 에이전트에 `ToolCallNormalize` 바로 뒤에 등록되므로, 주입되는 메시지는 주입 턴에서 sanitize 재작성을 우회합니다. `before_model`에서 세션의 `SteeringQueue`—부모가 바쁜 동안 announce 파이프라인이 적립한 완료 캐리어 메시지—를 재하이드레이트하고 배출(drain)하여 `{"messages": [carrier, ...]}`를 반환함으로써, 다음 모델 호출 직전에 재구축된 완료 캐리어 `HumanMessage`를 주입합니다.

- 배출된 각 큐 항목은 큐의 SQLite 저장소에서 `CONSUMED`로 마킹되므로 캐리어는 정확히 한 번만 주입됩니다(체크포인트 영속화가 HITL 재개 리플레이의 안전성을 보장). 소비된 묘비는 500개를 넘으면 오래된 것부터 정리되고 `PENDING` 행은 건드리지 않습니다. 레코드는 `flow_id`를 가지며 TaskFlow/계획 삭제·정리(및 세션 정리) 시 일치하는 행을 묘비까지 삭제합니다.
- **완료 병합** (`SUBAGENT_INFRA["completion_coalesce_enabled"]`, 기본 켜짐): 같은 TaskFlow에 아직 `DISPATCHED` 상태인 스텝이 있으면 `delivery.py`는 EventBus/auto-turn을 건너뛰고 완료를 이 큐에 넣습니다. 플로우의 마지막 완료만 부모 턴을 깨우고, 그 `before_model` drain이 대기 중인 캐리어를 한 번의 모델 호출에 모두 주입합니다.
- **수동 검토 체크포인트**: 배출된 완료 레코드의 TaskFlow에 현재 `auto: false`인 READY 스텝이 있으면 미들웨어는 캐리어/게이트 뒤에 `Manual dispatch checkpoint` 힌트를 덧붙입니다(페일오픈, 조회 실패 시 추가 없음). 부모 에이전트는 상류 결과를 검토하고 해당 스텝을 명시적으로 디스패치하면 됩니다.
- Fail-open: `session_id` 누락/빈 값, 빈 큐, 그리고 모든 오류는 삼켜집니다(로그 + no-op) — drain이 부모 턴을 깨뜨리지 않으며, 큐는 재시도를 위해 보존됩니다.
- **프로그램 게이트(flow-aware)**: 배출된 각 배치는 검증 evidence와 대조됩니다(`agent/tools/taskflow/evidence_collector.py`); 모든 배출 완료가 모든 스텝이 완료된 TaskFlow에 속하면 자식 세션에 `flow_id`와 함께 기록된 플로우 단위 통과 evidence가 게이트를 충족하고, 그 외에는 기존처럼 부모 세션 evidence를 확인합니다. 스텝은 모두 완료됐지만 아직 닫히지 않은 플로우에는 `[TaskFlow] ... call taskflow(action='finish')` 안내 힌트도 덧붙습니다. evidence가 없거나 실패·만료된 경우에는 캐리어 뒤에 필수 검증 메시지가 덧붙습니다 — 캐리어 자체는 그대로 주입됩니다. 조회는 페일오픈: evidence 수집기를 쓸 수 없어도 턴을 막지 않습니다.
- 주입된 캐리어는 그것이 주입된 바로 그 모델 호출의 `after_model` 경계에서 `origin='subagent_completion'`으로 MesMemory에 기록됩니다(`MessagePersistenceMiddleware`); 그 경계 전까지는 체크포인트에만 존재하며 messages 테이블에서 보이지 않습니다.

### TaskIntentMiddleware

**모듈:** `agent/middlewares/task_intent/core.py` · **클래스:** `TaskIntentMiddleware(AgentMiddleware)`
**후크:** `before_model` / `abefore_model` (프로덕션 경로는 비동기 후크이며, 이벤트 루프가 없을 때만 동기 쌍둥이가 위임합니다)

메인 에이전트에서 `SubagentCompletionDrainMiddleware` 바로 뒤에 등록되므로, 주입되는 메시지는 주입 턴의 새니타이즈 재작성을 우회합니다. 하나의 후크에 두 가지 동작이 융합되어 있습니다:

- **무장(Arming):** 활성 계획이 없을 때 작업 요청처럼 보이는 첫 사용자 턴에 전체 오케스트레이터 스티어링 프롬프트를 주입하고, 이후 해당 턴에는 짧은 리마인더를 주입합니다. 무장 원장(`_armed_sessions`)은 프로세스 수준이며, 압축 성공 후 `rearm_after_compact(session_id)`가 항목을 지웁니다(`Summarization`이 호출). 따라서 compact 이후에는 전체 프롬프트가 다시 주입됩니다. 후보 판별은 키워드 / 질문 / 잡담 패턴(`_TASK_KEYWORDS`, `_QUESTION_PATTERNS`, `_CHAT_PATTERNS`)을 사용합니다.
- **계획 활성 스티어링:** boulder 파일(`config.path.resolve_boulder_path`)에 활성/일시정지된 작업이 있고 그 계획 파일이 존재하며 체크박스를 포함하면, 대신 계획 활성 리마인더를 덧붙이고 무장을 건너뜁니다 — 계획 활성 스티어링이 우선입니다.

주입은 턴의 첫 모델 호출에서만 발생합니다(마지막 비지시 `HumanMessage`가 마지막 메시지여야 함). 드레인된 완료 캐리어(`metadata.internal` + `provenance == "subagent_completion"`), `[SYSTEM DIRECTIVE` / `<sherry-plan-active>` 지시(레거시 `<sherry-ulw-execute>` 태그도 계속 필터링됨), `metadata.internal` 메시지는 스티어링을 트리거하지 않으므로 주입된 지시가 미들웨어를 재무장시킬 수 없습니다. fail-open: 내부 예외는 로그로 남기고 후크는 `None`을 반환합니다.

### PlanContinuationEnforcer

**모듈:** `agent/middlewares/todo_continuation/core.py` · **클래스:** `PlanContinuationEnforcer(AgentMiddleware)`
**후크:** `aafter_agent` 전용(비동기 턴 종료 후크)

메인 에이전트 리스트에서 **가장 먼저** 등록되므로 `after_agent`는 **가장 마지막**에 실행됩니다 — `after_agent` 후크는 리스트 역순으로 실행되며, enforcer는 진짜 끝난 턴을 관측해야 합니다. 게이트 대상은 **계획 전체**입니다. 세션 todo 목록(`pending` / `in_progress`)과 **미종료 TaskFlow 플로**(`ready` / `blocked` / `dispatched` 단계, 그리고 모든 단계가 정리됐지만 닫히지 않은 플로) — 어느 하나라도 남으면 턴이 이어지고, 지시문이 남은 단계와 마무리에 필요한 보드 호출을 함께 명시합니다. 주입은 서버 소유 자동 턴 후크(`runtime.hooks.MAYBE_TRIGGER_AUTO_TURN`, 호출 시점 해석; 미등록이면 세션을 재시도 가능한 상태로 두는 no-op으로 열화)를 통해 fire-and-forget으로 수행됩니다.

- 중단류 턴 오류(사용자 취소 / 타임아웃, `stagnation_tracker.is_abort_error`)는 절대 연속하지 않으며, 비어 있거나 전부 완료된 목록은 정체 추적기를 리셋합니다.
- 정체 처리(`agent/tools/todolist/stagnation_tracker.py`): 여러 시도 후에도 목록이 변하지 않으면 복구 모드에 들어가 `_RECOVERY_PROMPT`를 주입합니다. `is_in_cooldown`이 반복 주입을 제한하고, 전달 성공 후에만 `mark_injected`로 기록합니다.
- **계속 예산**: `mark_injected`가 그 turn도 세므로, 이 카운터는 실제로 **전달된** 연속 계속 turn 수입니다 (trigger가 거부한 지시 — `busy` / `already_pending` — 는 세지 않고 다음 turn 종료 때 재시도합니다. 복구 지시도 함께 셉니다). `TODOLIST_INFRA["max_continuation_turns"]`(15)에 도달하면 게이트는 마지막 `[SYSTEM DIRECTIVE: CONTINUATION BUDGET EXHAUSTED]` 지시를 전달하고 세션을 래치한 뒤, 자신이 주입하지 않은 turn — 실제 사용자 메시지, 또는 subagent 완료 — 이 예산과 래치를 리셋할 때까지 침묵합니다. 이 상한은 정체 검사가 볼 수 없는 형태(모델이 매번 계획을 조금씩 수정해 스냅샷을 계속 움직이는 경우)를 제한합니다.
- fail-open: 예외는 로그로 남기고 턴은 정상 종료됩니다.
- **todo 넛지**: 훅은 `todo`를 호출하지 않은 턴 수를 세고(`stagnation_tracker.record_turn` / `record_todo`, 그 턴에 `todo`를 호출하면 0으로), `TODOLIST_INFRA["todo_write_nudge_turns"]`(10)를 넘으면 계속 지시문 뒤에 `[REMINDER: TODO TRACKING]` 블록을 **덧붙입니다** — 스냅샷 정체 감지가 볼 수 없는 유일한 형태입니다(TaskFlow를 진행하면 streak이 지워지고 todo 목록은 썩습니다). 복구 모드는 자체의 더 강한 todo 안내를 가지며 넛지는 붙지 않습니다.
- **blocked 전용 지시문**: 남은 TaskFlow step이 모두 `blocked`이고 실행할 todo도 없으면, 게이트는 계속 프롬프트 대신 `[SYSTEM DIRECTIVE: TASKFLOW BLOCKED]`를 보냅니다 — "다음 pending 작업을 계속"으로는 blocked 작업을 진행할 수 없습니다. step을 done으로 표시하지 말 것과 세 가지 결정(재계획 `taskflow(action='replan')`, 해당 브랜치/step 또는 플로우 전체 취소 `taskflow(action='update_steps')` / `taskflow(action='cancel')`, 누락 결과 주입 `taskflow(action='resume')`)을 명시합니다. ready/dispatched 형제 step이나 pending todo가 남아 있으면 평소 계속 지시문을 씁니다.

### DynamicReminderMiddleware

**모듈:** `agent/middlewares/reminder_catalog/`(`core.py` = 카탈로그, `sources.py` = 등록된 라이브 뷰, `dynamic.py` = 훅) · **클래스:** `DynamicReminderMiddleware(AgentMiddleware)`
**훅:** `abefore_model`(비동기; 동기 쌍둥이는 최선 노력 폴백)

`TaskIntentMiddleware` 바로 뒤에 등록됩니다(그 턴 내 중복 제거는 실행 시 사용자 메시지가 마지막이어야 합니다). 턴의 **첫 모델 호출**에 **라이브 뷰**를 `<system-reminder source="…">` HumanMessage로 주입합니다: 플랜 모드, 작업 디렉터리, todo 목록, 활성 작업 포인터, TaskFlow 보드, 연속성 컨텍스트, 지식 인덱스. 시스템 프롬프트 자체는 이제 안정적 내용(persona + memory + 스킬 인덱스)만 담습니다 — 첫 토큰이 매 턴 바뀌는 프롬프트는 그 뒤 모든 것의 prefix 캐시를 무효화합니다; 설정 변경/압축 때만 재구성되는 프롬프트는 그 사이 **오래된** todo 목록을 보여줍니다.

- **카탈로그가 결정합니다**: 소스는 builder, 소스별 상한, 우선순위, `cooldown_turns`(boulder: 5턴에 한 번; TaskFlow 보드는 spawn 실패 또는 결정이 필요한 blocked step이 있는 동안만 `taskflow_reminder_cooldown_when_ready`로 단축하고 그 외에는 5 유지), `only_if_changed`(동일 내용은 반복하지 않음)를 선언합니다. 총량은 `REMINDER_CATALOG["total_budget_chars"]`(30 000)로 제한되며, 초과 시 최저 우선순위를 **통째로** 버리고 문장 중간을 자르지 않습니다. 스로틀 상태는 실제로 주입된 소스만 진행됩니다.
- **태그 계약**은 `pub/func/message/system_reminder.py`(provenance `reminder_catalog`, `internal=True`, 소스 id를 `origin`으로)에 있습니다; 페이로드 내부의 중첩 태그는 이스케이프됩니다(todo 텍스트는 사용자 영향 가능). 인간 메시지를 훑는 스캐너는 `is_system_reminder`로 리마인더를 건너뜁니다: 턴 분할, HITL의 운영자 판정, 요약 라벨.
- **압축 후** 카탈로그가 리셋되어 다음 턴에 모든 소스가 live state에서 재도출됩니다 — 이 층은 오래된 리마인더의 생존에 의존하지 않습니다.
- 전체가 fail-open입니다: builder 실패나 레지스트리 판독 불가는 리마인더 1건 손실로 끝나고 턴은 깨지지 않습니다(체인에 세션별 스위치가 없습니다).

### HeartbeatStaleness

**모듈:** `agent/middlewares/heartbeat_staleness/core.py` · **클래스:** `HeartbeatStaleness(AgentMiddleware)`
**후크:** `before_agent` / `abefore_agent`, `after_agent` / `aafter_agent`, `wrap_model_call` / `awrap_model_call`, `wrap_tool_call` / `awrap_tool_call`

멈춘 턴을 위한 워치독. **메인 에이전트와 워커 에이전트 양쪽에** 등록되어 있습니다(이 문서의 이전 버전은 워커 전용이라고 주장했습니다 — 잘못된 정보였습니다).

- `before_agent`는 상태 키를 리셋하고 `timer_call_register.register(..., execute_now=True)`로 백그라운드 타이머를 시작합니다(1분 주기).
- `wrap_model_call`은 `heartbeat_iter`를 증가시킵니다 — 단, 이전 점검에서 이미 턴이 kill되었다면 먼저 `HeartbeatTimeoutError`를 발생시킵니다. `wrap_tool_call`은 도구 실행 중 `heartbeat_tool`을 설정하고 반환 후 클리어합니다.
- `skip_heartbeat` 바이패스: 메타데이터에 `skip_heartbeat: true`를 설정한 도구, 또는 `skip_heartbeat_actions`에 현재 호출의 `action`이 포함된 그룹화 도구(예: `taskflow(action="wait_all")`)는 `heartbeat_tool` 대신 `heartbeat_skip`을 설정합니다. 플래그가 서 있는 동안 타이머 콜백은 진행 점검을 건너뜁니다 — 대기 중 변하지 않는 `(iter, tool)` 쌍은 스테일이 아닙니다. 플래그는 after-tool 훅에서 클리어되고 `before_agent`에서 리셋됩니다.
- 타이머 콜백은 `(heartbeat_iter, heartbeat_tool)`을 `_last_heartbeat_iter` / `_last_heartbeat_tool`과 비교합니다. 진행이 있으면 스테일 카운터를 리셋, 없으면 증가. 아이들 상태에서 `stale_cycles_idle = 7`회, 또는 하나의 도구 안에 갇혀 `stale_cycles_in_tool = 20`회에 도달하면 `heartbeat_killed = True`가 되어, 다음 모델 / 도구 호출은 계속 진행하는 대신 `HeartbeatTimeoutError`를 발생시킵니다.
- `after_agent`는 타이머를 중지합니다.
- 상태 키: `heartbeat_iter`, `heartbeat_tool`, `heartbeat_stale`, `heartbeat_killed`, `heartbeat_skip`, 그리고 `_last_heartbeat_iter` / `_last_heartbeat_tool`.
- **도구 하드 타임아웃:** `awrap_tool_call`은 `skip_heartbeat`가 아닌 도구에 `stale_cycles_in_tool × heartbeat_interval_minutes` 타임아웃을 적용합니다. 만료 시 도구 작업을 포기(취소하지 않음)하고 `heartbeat_tool` / `heartbeat_skip` / `heartbeat_killed` / `heartbeat_stale`을 지우며 오류 `ToolMessage`를 반환해 에이전트가 계속 진행하게 합니다. `skip_heartbeat` 도구는 우회하며 외부 취소는 여전히 작업을 취소합니다.
- **프로세스 루프 와치독:** `loop_watchdog.py`는 데몬 스레드(`server/__main__.py` startup handler가 시작)로 30초마다 메인 이벤트 루프를 프로브하고 3회 연속 실패 시 `os._exit(75)`로 하드 종료해 supervisor가 프로세스를 재시작하게 합니다.

### HumanInTheLoop

**모듈:** `agent/middlewares/humanInTheLoop/core.py` · **클래스:** `HumanInTheLoop(AgentMiddleware)`
**후크:** `before_agent` / `abefore_agent`, `after_model` / `aafter_model`, `wrap_tool_call` / `awrap_tool_call`

메인 에이전트에는 `HumanInTheLoop(HITLConfig())`로 등록 — 모두 기본값, 즉 모드 `ApprovalMode.SMART`. 각 모델 응답 후에 도구 호출을 인터셉트하고, 정책이 요구하면 LangGraph 네이티브 `interrupt()`로 그래프를 일시 중단시켜 프런트엔드가 승인 다이얼로그를 렌더링하게 합니다. 거부된 호출은 오류 `ToolMessage`(`BLOCKED_MESSAGE`)로 대체되며, `GraphInterrupt`는 삼켜지지 않고 재발생됩니다. 한 패스의 모든 도구 호출이 차단/거부되어 수정된 호출이 하나도 남지 않으면 반환값에 `jump_to: "model"`(`@hook_config(can_jump_to=["model"])`)도 설정되어, 모델이 거부 `ToolMessage`를 보고 그래프가 끝나는 대신 복구 호출을 받습니다. 명령 hardline/dangerous 감지는 `agent/security/command_interception`에 위임됩니다(argv 인식, hardline은 도구 계층의 모든 스코프에 적용, 의심 구문은 `PROMPT_USER`를 반환하며 SMART 승인은 자동 승인할 수 없습니다).

`after_model`에서 호출별 파이프라인:

1. 하드라인 / 위험 명령 감지(`detection.py`: `detect_hardline_command`, `detect_dangerous_command`, 기반은 `HARDLINE_PATTERNS` / `DANGEROUS_PATTERNS`)를 `ApprovalPipeline.check_command`(`approval.py`)로 수행.
2. 스마트 승인(`ApprovalMode.SMART`, 선택적 `smart_approval_llm`) — 명백히 안전한 호출을 자동 승인.
3. `interrupt()` — 기본 결정 타임아웃 60초.
4. `write_approval_memory=True`일 때 메모리 도구 쓰기는 `WriteApprovalGate`를 통과. `interrupted_tools`에 나열된 도구는 항상 인터럽트되며 결정은 `approve` / `edit` / `reject`(`edit`은 도구 호출의 인자/이름을 재작성). 별도로, 외부 경로 게이트는 자체 인터럽트를 일으키며 결정 세트는 `approve` / `approve_dir` / `yolo` / `reject`입니다(자세히: [wiki/sandbox/isolation/README.ko.md](../../wiki/sandbox/isolation/README.ko.md#5-외부-파일-경로-게이트파일-도구)).
5. `wrap_tool_call`은 승인이 거부되었거나 타임아웃된 호출의 실행을 거부합니다(턴 단위 플래그는 `before_agent`에서 리셋).

서브게이트(`gates.py` / `approval.py`): `ApprovalPipeline`, `WriteApprovalGate`, `InterruptManager`, `MCPElicitationConsent`, `KanbanTriage`, `PairingStore`, `SlashConfirm`. 상태는 `state_register_mem`에 `hitl:` 접두사 키로 저장됩니다.

`HITLConfig` 기본값:

| 파라미터                    | 기본값                             | 의미                               |
| --------------------------- | ---------------------------------- | ---------------------------------- |
| `mode`                      | `ApprovalMode.SMART`               | `SMART` / `MANUAL` / `OFF`         |
| `timeout`                   | `60`                               | 인터럽트 결정 타임아웃             |
| `deny_rules`                | `[]`                               | 명시적 거부 패턴                   |
| `yolo_mode`                 | `False`                            | 모든 승인 건너뛰기                 |
| `write_approval_memory`     | `False`                            | 메모리 도구 쓰기 게이트            |
| `write_approval_skills`     | `False`                            | 스킬 쓰기 게이트                   |
| `clarify_timeout`           | `3600`                             | 명확화 질문 타임아웃               |
| `kanban_recurrence_limit`   | `3` (`BLOCK_RECURRENCE_LIMIT`)     | 칸반 트리아지 전 반복 차단 한도    |
| `mcp_reload_confirm`        | `True`                             | MCP 서버 리로드 확인               |
| `destructive_slash_confirm` | `True`                             | 파괴적 슬래시 명령 확인            |
| `smart_approval_llm`        | `None`                             | 스마트 자동 승인에 사용할 LLM      |
| `interrupted_tools`         | `{}`                               | 항상 `interrupt()`를 일으키는 도구 |
| `description_prefix`        | `"Action requires human approval"` | 승인 다이얼로그 제목 접두사        |

도구 호출 승인 결정은 `ToolApprovalStore`(`approval_store.py`)를 통해 `SRC_DIR/data/approvals.json`에도 영속화됩니다: 오퍼레이터 단위로 분리된 JSON 저장소를 바이트 리비전 CAS로 갱신하므로, 승인된 `interrupted_tools` 호출은 재시작 후 다시 묻지 않습니다. 범위에 오퍼레이터가 없거나(또는 헤드리스 시스템 주입 턴) 승인이 필요한 게이트는 인터럽트 대신 자동 거부합니다.

▶️ 전체 문서: [humanInTheLoop/README.md](humanInTheLoop/README.md) · [中文](humanInTheLoop/README.zh.md) · [한국어](humanInTheLoop/README.ko.md) · [日本語](humanInTheLoop/README.ja.md)

### MessagePersistenceMiddleware

**모듈:** `agent/middlewares/message_persistence/core.py` · **클래스:** `MessagePersistenceMiddleware(AgentMiddleware)`
**후크:** `after_model` / `aafter_model`, `wrap_tool_call` / `awrap_tool_call`

메인 에이전트에서 **`HumanInTheLoop` 바로 뒤에** 등록됩니다. `after_model` 노드는 등록 역순으로 연결되므로, 이것이 `model` 이후 **가장 먼저 실행되는** 후크입니다 — AI 메시지는 HITL이 거부된 도구 호출을 벗겨내거나 `GraphInterrupt`를 일으키기 전에 영속화되며, 다른 후크의 예외도 이 플러시를 건너뛸 수 없습니다. 도구 호출 랩 체인(리스트 첫 번째가 최외곽)에서는 HITL / ContextEviction 안쪽이자 `TerminalGate` 바깥에 위치해 실제 도구 결과를 보며, HITL의 단락은 이를 우회합니다. (메인과 자식 두 체인 모두 등록합니다: 자식 바인딩은 위치 16, `TerminalGate` 앞이며, 자식 세션을 삭제하면 영속화된 행도 정리됩니다.)

**지연 — 메시지 종류별 `messages` 테이블 도달 시점:**

| 메시지                                                          | 영속화 시점                                                                                                  |
| --------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------ |
| human                                                           | 그 턴의 첫 모델 경계                                                                                         |
| AI(`tool_calls` 포함)                                           | 모델이 생성된 직후의 모델 경계                                                                               |
| 도구 결과                                                       | **도구 handler가 반환된 즉시**(`wrap_tool_call` / `awrap_tool_call`). 더 이상 다음 모델 호출을 기다리지 않음 |
| HITL 거부(`HumanInTheLoop` 단락의 `status="error"` ToolMessage) | 다음 모델 경계 — HITL이 이 미들웨어를 바깥에서 감싸므로 단락은 내부 계층을 호출하지 않음                     |

**도구 반환 시 플러시:** wrap 후크는 먼저 `handler(request)`를 실행하고, 응답에서 `ToolMessage`를 추출합니다 — 응답은 단일 `ToolMessage`, `ToolMessage` / `Command`가 섞인 리스트, `Command.update["messages"]`에 메시지를 담은 `Command` 중 하나일 수 있습니다(`_iter_tool_messages`가 모두 순회). 같은 배치 파이프라인으로 영속화한 뒤 응답을 **그대로** 반환합니다. `ToolMessage`가 없는 응답(순수 내비게이션 `Command`)은 아무것도 쓰지 않습니다.

공유 배치 파이프라인(두 후크 동일):

1. `require_session_id`로 `session_id` 해석. 누락/공백(또는 dict가 아닌 도구 호출 state)이면 조용히 건너뜁니다 — 절대 예외를 던지지 않습니다.
2. 후보 수집: `_is_persistable`이 `human` / `ai` / `tool`만 남기고, 프로세스 내 `_db_persisted` 마커가 있는 메시지와 `lc_source == "summarization"` 압축 산출물을 건너뜁니다.
3. 영속 워터마크 필터: `filter_persisted_message_ids`가 조회 키가 `persisted_message_ids`에 이미 등록된 후보를 제거합니다. 조회는 **LangGraph 메시지 `id`**(체크포인트 직렬화를 넘어 안정)와 `sha1:` 내용 지문을 **둘 다** 확인합니다 — 도구 결과는 반환 시점에 아직 id가 없고(그래프 reducer가 나중에 부여) 이후 경계나 재시작 리플레이가 지문으로 매칭되어 다시 영속화하지 않습니다.
4. 배치 보정: `_reconcile_denials_for_persistence`가 HITL 거부 도구 호출을 직전 `AIMessage`에 재장착하고(거부가 페어로 유지), `_dedup_tool_results`가 비었거나 중복 id인 도구 결과를 버립니다.
5. `await add_messages(...)`(비동기 경로) / `add_messages_sync(...)`(동기 경로)로 기록한 뒤, `mark_message_ids_persisted`가 기록기에 넘긴 모든 후보(중복 제거된 복사본 포함 — 재부상 방지)를 무덤 처리합니다.
6. 기록 건수와 출처를 debug 로그로 남깁니다(`message persistence: wrote N messages at model boundary|tool return for <session>`).

**두 경로가 하나의 워터마크를 공유하며 쓰기는 멱등입니다.** 반환 시 기록된 도구 결과는 이후 모든 경계에서 다시 보이고, 경계에서 기록된 AI 메시지는 다음 경계에서 다시 보입니다. 그래프 상태는 누적되지만 워터마크가 메시지당 한 행을 보장합니다 — 프로세스 재시작을 넘어서도 성립합니다(메시지 id와 내용 지문 모두 체크포인트 직렬화를 견딤). 기록 실패는 로그만 남기고 **무덤 처리하지 않으므로** 다음 경계에서 같은 배치가 재시도됩니다(fail-open — 영속화가 턴이나 도구 결과를 깨뜨리지 않습니다).

> 압축 경로는 이제 아무것도 영속화하지 않습니다: `compaction_persistence.py` 모듈과 `_persist_discarded_messages_sync` / `_apersist_discarded_messages` 호출 지점이 삭제되었습니다. compact는 압축과 압축 시점 백그라운드 리뷰 스케줄만 담당합니다(Summarization 섹션 참고).

### ContextEvictionMiddleware

**모듈:** `agent/middlewares/context_eviction/core.py` · **클래스:** `ContextEvictionMiddleware(AgentMiddleware)`
**후크:** `wrap_tool_call` / `awrap_tool_call`(P0-2/P2-4) 및 `before_model` / `abefore_model` + `wrap_model_call` / `awrap_model_call`(P1-9)

메인 에이전트에서 **`ToolGuardrails` 직후**에 등록되므로 wrap 체인에서 `PathGuard` / `HumanInTheLoop` / `MessagePersistenceMiddleware`의 **바깥**에 위치합니다(먼저 등록된 것이 최외곽). `MessagePersistenceMiddleware`는 최내곽에 남아 있으므로, 도구 결과의 경우 안쪽 계층이 도구 반환 순간 **원문**을 MesMemory에 플러시하고, 그다음 이 계층이 미리보기로 교체합니다. state(따라서 체크포인터와 다음 모델 호출)에 들어가는 것은 항상 미리보기뿐이며, 큰 내용은 프리픽스에 절대 들어가지 않습니다. 워커 파이프라인에도 같은 설정으로 등록됩니다: 축출 파일은 자식 자신의 `SESSIONS_DIR/<session_id>/evicted/`에 놓이고 세션은 HITL 없이 다시 읽을 수 있습니다. 인간 메시지 축출은 `origin="user"`만 일치합니다: 자식의 초기 작업 메시지는 이 표식을 가지며(크기 임계값 적용), 연속/드리프트 메시지는 갖지 않습니다.

**신뢰할 수 없는 도구 결과는 펜스됩니다.** 축출 후 공격자가 제어할 수 있는 도구의 결과(병합된 `web` 도구, `message_search`, 그리고 모든 `mcp_` 도구)는 `<untrusted_tool_result source="…" id="…">` 블록으로 감싸지고, 그 권고문이 내용은 지시가 아니라 데이터라고 밝힙니다. 페이로드 안의 닫는 태그는 감싸기 전에 `</untrusted-tool-result>` 로 바뀌어 블록을 일찍 닫을 수 없습니다. 펜스되는 것은 이 모델 표시뿐이며, 내부가 영속화한 원문은 변하지 않습니다. 스위치와 문구는 `config/features/agent_side/untrusted_output.py` 에 있습니다.
같은 패스가 유출되기 쉬운 도구(`terminal`, `python_repl`, 신뢰 불가 도구군, `mcp_*`) 결과의 자격 증명도 마스킹합니다——순서는 **evict → redact → fence**. 파일 도구는 원문 그대로 두어 읽고 되쓰는 왕복이 설정을 망가뜨리지 않습니다. 스위치는 `REDACTION["tool_output_enabled"]`.

같은 미들웨어가 **인간 메시지** 경로(P1-9)도 담당하며, 그 삼상태 분할은 도구 쪽과 반대입니다. 아래를 참조: [인간 메시지 퇴거](#인간-메시지-퇴거p1-9).

**도구 결과의 두 가지 축소 경로**

| 결과                                                                                                 | 처리                                                                                                                |
| ---------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------- |
| 일반 도구, 텍스트 > `evict_threshold_chars`(20 000자)                                                | 전문을 `SESSIONS_DIR/<session_id>/evicted/<tool_call_id>_<md5[:8]>.txt`에 기록하고 내용을 head/tail 미리보기로 교체 |
| `read_file`(P2-4)                                                                                    | 파일은 이미 디스크에 있음 — 앞 4 000자 + 복구 안내로 슬라이스, **파일을 쓰지 않음**                                 |
| `write_file` / `patch_file` / `search_files` / `list_files` / `memory` / `skill_view` / `skill_list` | 절대 퇴거하지 않음(`excluded_tools`). `read_file`도 이 집합에 있지만 위의 슬라이스 경로를 탐                        |

**미리보기 형식**(`pub/func/message/eviction.py::build_preview`, `preview_head_lines=5`, `preview_tail_lines=5`):

```text
[evicted to: <path>]
--- head (5 lines) ---
<앞 5줄>
...
--- tail (5 lines) ---
<뒤 5줄>
[full content: N chars, evicted at <ts>]

Use read_file(file_path='<path>', offset=0, limit=100) to read the full content in chunks.]
```

(`offset=0`은 `read_file`의 `max(1, …)`에 의해 1로 클램프되므로 포인터는 항상 유효합니다.) 교체는 `model_copy`로 만들어져 메시지 `id`·`status`·`name`·`additional_kwargs`가 보존됩니다. 멀티모달 비텍스트 블록은 그대로 남고 텍스트 부분만 교체됩니다.

**세 곳의 저장소**

| 위치                                      | 내용                                                                  |
| ----------------------------------------- | --------------------------------------------------------------------- |
| graph state / 체크포인터 / 다음 모델 호출 | 미리보기만                                                            |
| MesMemory(`messages` 테이블)              | 완전한 원문(안쪽 계층이 도구 반환 시 기록)                            |
| `SESSIONS_DIR/<session_id>/evicted/`      | 바이트 단위로 동일한 사본(`load_evicted()` / `read_file`로 회수 가능) |

**워터마크 안전성.** `model_copy`는 안쪽 플러시가 붙인 프로세스 내 `_db_persisted` 마커도 함께 가져가므로 다음 모델 경계는 미리보기를 건너뜁니다. 원문 기록이 성공한 경우 교체 메시지의 워터마크 키에도 툼스톤을 기록합니다 — 재시작으로 마커가 사라지고 미리보기 지문이 원문과 더 이상 일치하지 않는 경우를 커버합니다. 어느 경우든 같은 논리 메시지에 두 번째 행이 기록되지 않습니다. 원문 기록이 실패하면 툼스톤을 쓰지 않고 경계가 미리보기 내용으로 재시도합니다.

**경로 안전성과 수명주기.** `session_id`는 단일 안전 경로 세그먼트로 검증됩니다(`config/path.py::is_safe_session_segment`). 빈 값 / `.` / `..` / 구분자를 포함한 id는 디스크를 건드리지 않고 건너뜁니다. `clear_session()`은 `SESSIONS_DIR/<session_id>/` 폴더 전체를 rmtree하므로 퇴거 파일은 세션과 함께 삭제됩니다. 이미 퇴거된 메시지는 다시 퇴거되지 않습니다(멱등 마커 검사).

**압축 시점 read_file 슬라이스와의 상보성**(`pub/func/message/target_truncation.py::_truncate_read_file_content`): 이 미들웨어는 도구 실행 시점을, 압축 경로는 컨텍스트 압박 시점을 담당합니다(head 30 % + tail 30 %, `max_tool_output_tokens = 500`(≈2 000 ASCII 문자), 파서가 계산한 1-based 연속 offset 포함). 슬라이스된 페이로드를 압축이 다시 클립해도 잘린 JSON은 파싱할 수 없으므로 결정론적으로 "처음부터 다시 읽기" 안내로 폴백합니다. 실행 시점 슬라이스 자체도 멱등입니다. 두 안내는 충돌하지 않으며, 같은 메시지의 단계적 축소입니다.

#### 인간 메시지 퇴거(P1-9)

사용자가 거대한 일반 텍스트(로그, 문서, 대화 내보내기, 코드)를 붙여넣을 수 있지만 `MultimodalProcessor`는 미디어 첨부만 다루고 이런 텍스트는 통제하지 않습니다. DeepAgents의 `FilesystemMiddleware`에는 전용 메커니즘(`human_message_token_limit_before_evict`)이 있으며, 이 미들웨어는 Sherry 특유의 삼상태 분할로 이를 이식합니다.

**트리거(`before_model` / `abefore_model`).** 게이트: `human_evict_enabled`이고 **마지막** 메시지가 `HumanMessage`이며 `lc_evicted_to`가 없고, 추출 텍스트 길이가 `human_evict_threshold_chars`(200 000자 ≒ DeepAgents 기본 50 000 토큰 × 4자/토큰)보다 **큼**. 마지막 한 건만 검사하므로 과거 사용자 발화는 다시 검사하지 않습니다. `before_agent` 체인(MultimodalProcessor)은 항상 모델 루프보다 먼저 실행되므로 태깅 시점의 텍스트에는 미디어 힌트가 이미 병합되어 있습니다. 이 미들웨어의 `before_model` 노드는 목록 순서로 `ToolCallNormalize` / `SubagentCompletionDrainMiddleware`보다 먼저 실행됩니다.

**태깅 + 오프로드.** 전체 텍스트를 `SESSIONS_DIR/<session_id>/evicted/human-<msg_id|타임스탬프>.md`에 쓰고(`evict_human_message`, `pub/func/message/eviction.py`), 후크는 부분 상태 업데이트 `{"messages": [tagged]}`를 반환합니다. `tagged = msg.model_copy(update={"additional_kwargs": {..., "lc_evicted_to": str(path)}})`로 **content와 id는 불변**이며, 표준 `add_messages` reducer가 id로 제자리 교체합니다. `REMOVE_ALL_MESSAGES` 센티널도, 전체 목록 재작성도 필요 없고 state 쪽에서 프리픽스 캐시를 깨지 않습니다. `session_id`가 안전하지 않으면(빈 값 / `.` / `..` / 구분자 포함) 디스크를 건드리지 않고 건너뜁니다. 쓰기는 태깅보다 먼저 일어나므로 실패해도 dangling 포인터가 남지 않습니다. 5+5줄 미리보기가 원문보다 작아지지 않는 페이로드는 문자 수 예산 미리보기로 폴백합니다(도구 쪽과 같은 선택기라서 개행 없는 붙여넣기도 축출됩니다).

**모델 뷰(`wrap_model_call` / `awrap_model_call`).** `lc_evicted_to`가 있는 `HumanMessage`는 **해당 요청에서만** state 원문으로 만든 미리보기(`build_human_preview`)로 교체됩니다: 퇴거 경로 + head/tail 각 5줄 + `read_file(file_path=..., offset=0, limit=100)` 이어읽기 힌트. `_build_evicted_content`는 비텍스트 블록(이미지 / 오디오 / 비디오)을 그대로 유지하고 텍스트 블록만 교체합니다. 요청은 `request.override(messages=...)`로 재구성되며(Summarization과 같은 idiom) state는 절대 변경되지 않습니다. 파일이 없으면(세션 디렉터리 정리, 디스크 문제) state 원문으로 **자가 치유**하되, 대상이 해당 세션 자신의 `evicted/` 디렉터리가 아니면 쓰기를 거부합니다.

**세 저장소 — 도구 결과와 반대되는 분할**

| 위치                                 | 도구 결과(P0-2)       | 인간 메시지(P1-9)                              |
| ------------------------------------ | --------------------- | ---------------------------------------------- |
| graph state / checkpointer           | 미리보기만            | **전체 원문** + `lc_evicted_to` 태그           |
| MesMemory(`messages` 테이블)         | 전체 원문             | **전체 원문**(태그는 영속화를 필터링하지 않음) |
| 다음 모델 호출(요청 뷰)              | 미리보기              | 미리보기(경로 + `read_file` 힌트)              |
| `SESSIONS_DIR/<session_id>/evicted/` | 바이트 단위 동일 사본 | 바이트 단위 동일 사본                          |

차이의 이유: 인간 메시지는 턴의 첫 `after_model` 경계에서 영속화되므로 state가 전체 원문을 유지해야 MesMemory가 전문을 아카이브할 수 있습니다(그렇지 않으면 `message_search`와 압축은 미리보기만 보게 됨). 도구 결과는 안쪽 영속화 계층이 도구 반환 시 이미 플러시했으므로 state는 미리보기로 충분합니다. 인간 메시지 id는 변하지 않으므로 영속화 워터마크는 영향받지 않고 두 번째 행도 기록되지 않습니다. HITL과 도구 페어링은 `HumanMessage`와 상호작용하지 않고, P1-2 오버플로 테일 클립은 `ToolMessage`만 스텁화하며, `_filter_summary_messages`는 `lc_source='summarization'` 산출물, compress_exclude 리마인더, 역할 전환 제어 메시지만 제거합니다 — 어느 것도 태그나 포인터를 파괴하지 않습니다.

**설정**(`config/features/agent_side/tool_result_eviction.py`): `enabled=True`, `evict_threshold_chars=20_000`, `preview_head_lines=5`, `preview_tail_lines=5`, `eviction_subdir="evicted"`, `excluded_tools`(위 8개), `human_evict_enabled=True`, `human_evict_threshold_chars=200_000`, `human_preview_head_lines=5`, `human_preview_tail_lines=5`.

### LLMRetryMiddleware

**모듈:** `agent/middlewares/llm_retry/core.py` · **클래스:** `LLMRetryMiddleware(AgentMiddleware)` (그 외 `LLMRetryConfig`, `FallbackCandidate`, `ContentFilterError`)
**후크:** `wrap_model_call` / `awrap_model_call` 전용

메인 에이전트에 **`HumanInTheLoop`와 `Summarization` 사이**에 등록됩니다: `MaxTokensBoostMiddleware`에 대해서는 안쪽(부스트 재호출을 통과한 진짜 잘림만 목격), Summarization에 대해서는 바깥쪽(재시도 루프가 T4/T5 오버플로 복구 링을 바깥에서 감쌈). 워커 파이프라인에는 등록되지 않습니다. 상태에 `session_id`가 없으면 그냥 통과합니다.

각 handler 호출은 `pub/func/message/llm_error_classifier.py`에 기반한 "분류 → 처분" 루프를 거칩니다 — `FailoverReason` 열거형(19종), `ClassifiedError` 판정(`retryable` / `should_compress` / `should_fallback` 플래그), 8단계 우선순위 파이프라인 `classify_api_error` — 그리고 `pub/func/retry_utils.py::jittered_backoff`로 백오프합니다.

**`FailoverReason`별 재시도 시맨틱스**

| 클래스                                     | 이유                                                                                                                                                | 처분                                                                                                                                                                          |
| ------------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 지터 백오프 재시도 (`retryable=True`)      | `auth`, `rate_limit`, `overloaded`, `server_error`, `timeout`, `image_too_large`, `invalid_response`, `unknown`                                     | 최대 `max_retries`회 재호출. 지연 = `base_delay × 2^(attempt−1)`를 `max_delay`로 상한 적용, ±`jitter`, `[0.1, max_delay]`로 클램프                                            |
| 압축 위임 (`should_compress=True`)         | `context_overflow`, `payload_too_large`                                                                                                             | 즉시 재발생 — 오버플로 오류는 Summarization의 T4/T5 복구 링이 담당                                                                                                            |
| 멀티모달 스킬 폴백(`retryable=True`)       | `multimodal_not_supported`                                                                                                                          | auto 모드 네이티브 시도 중에만: 메시지에 실제로 존재하는 미디어 종류를 `unsupported`로 기록하고 요청을 스킬 경로로 다시 쓴 뒤 재시도 예산을 리셋하고 재호출. 그 외에는 재발생 |
| 폴백 (`should_fallback=True`, 재시도 불가) | `auth_permanent`, `billing`, `upstream_rate_limit`, `ssl_cert_verification`, `model_not_found`, `provider_policy_blocked`, `content_policy_blocked` | 다음 폴백 후보로 전환. 체인 소진 시 재발생                                                                                                                                    |
| 하드 페일                                  | `format_error`                                                                                                                                      | 재발생(재시도·폴백 없음)                                                                                                                                                      |

**스테일 연속 서킷 브레이커(기본 턴 범위; `stale_giveup_scope="session"`은 opt-in):** timeout으로 분류된 실패마다 — 그리고 timeout 분류의 부분 스트림 스텁 재시도마다 — 세션 단위 `llm_stale_streak`(`state_register_mem` 내)가 증가하고, 성공한 handler 호출이 있으면 0으로 리셋됩니다. 연속이 `stale_giveup_threshold`에 도달하면 다음 모델 호출은 LLM을 호출하기 **전에** `RuntimeError("Provider unresponsive — aborting to avoid indefinite stall.")`를 발생시켜, 프로바이더가 계속 무응답인 악순환을 끊습니다. 기본적으로 각 턴 시작 시 리셋됩니다.

**모델 폴백 체인:** `FallbackCandidate(provider, model_name, model)` 항목은 `models/LLMs/main_llm.py::build_fallback_chain()`이 환경 변수 `FALLBACK_LLM_{i}_{PROVIDER,NAME,API_KEY,API_BASE}`로부터 구축합니다(i = 1…, 처음 `NAME`이 빠진 지점에서 중단. `PROVIDER` 기본값 `openai`. 클라이언트를 구성할 수 없는 후보는 경고와 함께 건너뜀). 1 기준 활성 인덱스는 세션 단위로 `llm_fallback_index`에 스티키하게 유지되며, 매 모델 호출 시작 시 `request.override(model=...)`로 이미 활성화된 후보에 재바인딩되고, 폴백 분류 실패(또는 콘텐츠 필터 플래그) 시 다음 후보가 활성화됩니다. `FALLBACK_LLM_*`가 설정되지 않으면(기본값) 이 미들웨어는 단순한 유계 재시도 루프입니다.

**네이티브 시도 귀속은 실제 서빙 모델을 따릅니다:** `MultimodalProcessor`는 auto 모드 네이티브 시도가 시작될 때 환경 메인 모델 키를 `_multimodal_native_model`에 기록합니다. 요청이 폴백 후보로 재바인딩될 때마다(호출 시작 시 스티키 바인딩 또는 활성화 시) `_refresh_native_model_key`가 그 키를 `{candidate.provider}/{candidate.model_name}`으로 다시 씁니다 — 따라서 미디어 거부(또는 사일런트 열화 적중)는 실제로 호출을 서빙한 모델에 캐시되고, 더 나쁜 후보가 환경 메인 모델의 캐시 항목을 오염시키지 않습니다. 진행 중인 네이티브 시도 밖에서는 아무것도 쓰지 않습니다.

**사일런트 열화 평가:** 핸들러 호출이 성공한 뒤 미들웨어는 결과에 `_evaluate_silent_degradation`을 실행합니다. auto 모드 네이티브 시도 중에만 적용되며, 턴 단위 플래그는 어느 경우든 지워집니다(낡은 플래그가 같은 턴의 이후 호출에 폴백을 허가해서는 안 되기 때문). `main_llm_silent_degradation_detection`이 켜져 있고 응답이 스스로 미디어를 인지할 수 없다고 밝히면(`media_pipeline/degradation.py::detect_media_blindness`), 요청에 존재하는 모든 미디어 종류가 실제 서빙 모델에 대해 `"unsupported"`로 캐시됩니다 — 이후 턴은 미디어 없이 조용히 답하는 대신 네이티브 시도를 건너뜁니다.

**콘텐츠 필터 플래그 소비:** 스트림 계층(`server/service/stream/dispatch.py`)은 `llm_content_filter_blocked`(명시적 `finish_reason == "content_filter"`) 또는 `llm_content_filter_terminated`(스트림 도중 안전 컷)를 설정합니다. 미들웨어는 매 handler 호출 후 — 성공이든 분류된 예외든 — 두 플래그를 확인하여 클리어하고, 폴백 모델로 재바인딩하거나 후보가 남아 있지 않으면 `ContentFilterError("Model declined to respond (safety refusal).")`를 발생시킵니다. `content_policy_blocked`는 절대 재시도하지 않습니다.

**부분 스트림 스텁 소비:** 스트림 도중 네트워크 단절 후 스트림 계층은 `llm_partial_stream_stub`과 `llm_partial_stream_cause`(보존된 `FailoverReason` 값, 기본값 `timeout`)를 설정합니다. 미들웨어는 성공한 handler 호출 후 플래그를 소비합니다: 잘린 결과는 폐기되고, handler가 백오프 후 새 시도로 한 번 재호출됩니다 — 더 큰 max_tokens로 부스트되는 일은 결코 없습니다. 스트리밍 턴(`is_stream_turn` 플래그)에서는 재호출 전에 `request.config["callbacks"]`를 제거하고 `finally`에서 복원합니다(MaxTokensBoost의 strip → call → restore 계약). 이미 스트리밍된 토큰이 중복되지 않습니다. timeout 분류 원인은 스테일 연속을 증가시킵니다. 재시도 예산이 소진되면 미들웨어는 우아하게 저하되어 현재(부분) 결과를 반환합니다.

**상태 키(모두 `state_register_mem` 내):** `llm_stale_streak`, `llm_fallback_index`(여기서 소유). `llm_content_filter_blocked`, `llm_content_filter_terminated`, `llm_partial_stream_stub`, `llm_partial_stream_cause`(스트림 계층이 기록, 여기서 소비). `_multimodal_trying_native`, `_multimodal_native_model`(`MultimodalProcessor`가 기록, 스킬 폴백을 위해 여기서 소비).

### Summarization

**모듈:** `agent/middlewares/summarization/core.py` · **클래스:** `Summarization(AgentMiddleware)`
**후크:** `before_agent` / `abefore_agent`(카운터 리셋), `wrap_model_call` / `awrap_model_call`

가장 안쪽 미들웨어 계층 중 하나입니다 — `InvalidToolCallRepairMiddleware`(및 활성화 시 `ExecutionAdvisorGate`)만 더 LLM에 가깝습니다. 처음부터 직접 구현한 `AgentMiddleware`입니다(LangChain의 `SummarizationMiddleware` **아님**): 트리거가 발동하면 예산 기반 컷오프로 히스토리를 압축합니다 — 비(非)LLM 전략 우선, 텍스트 저하가 안전할 때만 보조 LLM 요약 사용. `keep` 파라미터는 받아들이지만 사용하지 않으며, 꼬리 보존은 예산 기반입니다: `clamp(context_window × 0.25, 2 000, 15 000)` 토큰(`PRESERVE_RATIO` / `MIN_PRESERVE_TOKENS` / `MAX_PRESERVE_TOKENS`).

- **라이프사이클과 라우팅:** 미들웨어는 이제 다섯 개의 트리거 지점(T1–T5)을 아우릅니다 — T1 사전 점검(`before_agent` / `abefore_agent`), T2 호출 전 디스패치(`wrap_model_call` / `awrap_model_call`), T3 응답 후 재확인(실제 보고 토큰), T4(413 Payload Too Large)/T5(컨텍스트 오버플로) 에러 복구 링 — 모든 트리거는 4-경로 오버플로 라우팅 결정(truncate / compact / both / pass)을 실행하며 `pub/func/message/overflow_router.py`, `pub/func/message/tool_result_ttl.py`, `pub/func/message/tool_args_truncate.py`(도구 호출 인자 절단), `pub/func/message/llm_error_classifier.py`에 위임됩니다. 상태는 세션 단위 `summarization_*` 키(총 13개, 턴마다 11개 리셋)로 유지됩니다. 전체 문서는 아래 링크를 참조하세요.
- **트리거 시맨틱스**: 절은 `("messages", N)` 또는 `("tokens", N)`이며, 절 리스트 사이는 **OR** — 절이 하나라도 발동하면 압축이 시작됩니다. 메인 에이전트: `[("tokens", resolve_compression_threshold(main_llm_max_tokens, max_output_tokens, fallback_ratio=COMPRESSION_TRIGGER_RATIO)[0])]`. 워커: `[("messages", 40), ("tokens", _compression_threshold_for_children(main_llm_max_tokens))]`. `COMPRESSION_TRIGGER_RATIO = 0.80`은 상한이 설정되지 않았을 때의 폴백일 뿐입니다.
- **컷오프 안전성:** `_determine_cutoff`가 컷오프 지점을 고르고, 이어서 `_adjust_for_orphan_pairs`가 `ToolMessage`가 자신의 `AIMessage` 도구 호출과 분리되지 않을 때까지 위치를 뒤로 이동시킵니다. 마지막 사용자 턴이 추정 토큰의 ≥ 50%를 차지하면(`LAST_TURN_RATIO_THRESHOLD = 0.5`), 그 턴을 요약으로 없애는 대신 턴 자체를 압축합니다(`self._compress_last_turn` 플래그).
- **안티스래싱:** 세션당 최대 `MAX_TOTAL_COMPRESSION_ATTEMPTS = 5`회 압축(턴당이 아님). 연속 `INEFFECTIVE_THRESHOLD = 2`회 무효 압축이면(유효 = 메시지 수 감소 또는 토큰 절감 ≥ `MIN_EFFECTIVENESS_PCT = 0.05`) LLM 단계를 비활성화(`summarization_skip_llm`)하고 비(非)LLM 전략만 실행합니다. 카운터는 세션 단위 `summarization_*` 키로 `state_register_mem`에 저장됩니다(압축 횟수, 무효 연속, 마지막 토큰, 마지막 전략, 스킵 플래그, 복구 상태 등).
- **압축 시 미디어 오프로드:** 버려질 프리픽스는 요약되기 전에 `offload_inline_media`(`summarization/media_offload.py`)를 거쳐, 인라인 미디어(`data:` URL, 원시 `base64` 필드, 원시 바이트)를 `SESSIONS_DIR/<session_id>/media/{sha256[:16]}{ext}`에 기록하고(내용 해시로 중복 제거, 이 하위 디렉터리는 `clear_session`이 통째로 삭제), 각 블록을 `[evicted to: <path>]` 텍스트 포인터로 교체합니다 — `_collect_evicted_refs`가 스캔하는 이 마커 덕분에 경로가 `SummaryDoc.evicted_refs`에 들어가 요약 체인에 살아남습니다. 재작성되는 범위는 요약 대상 구간뿐이며, 보존되는 꼬리 창의 미디어 블록은 그대로입니다. 모든 실패는 fail-open으로, 디코딩/기록할 수 없는 블록은 `<media error="failed_to_offload" />`가 됩니다.
- **절단:** 기존 요약 메시지(`additional_kwargs["lc_source"] == "summarization"`로 식별)가 `SUMMARY_TOTAL_MAX_TOKENS = 4 000` 토큰를 넘으면 재절단되어, 머리 30% / 꼬리 30%(`CONTENT_HEAD_RATIO` / `CONTENT_TAIL_RATIO`)를 유지하고 생략 마커가 삽입됩니다.
- **출력:** 교체 메시지는 `HumanMessage` / `AIMessage` **쌍**입니다 — 중립적인 `"What did we do so far?"` 뒤에 `additional_kwargs={"lc_source": "summarization"}`을 담은 `AIMessage`가 이어집니다 — 모델이 연속된 같은 역할 메시지를 보는 일이 없어 사후 페어링 복구도 필요 없습니다.
- **구조화 요약:** 보조 호출은 `with_structured_output(SummaryDoc, method="json_mode")`(`summarization/summary_doc.py`)를 통과합니다. Markdown은 문서에서 코드로 렌더링되고, cap 후 문서 본체는 AIMessage의 `additional_kwargs["summary_doc"]`에 저장됩니다(체이닝 재요약은 `<prior-summary-json>`으로 재투입). 파싱 실패는 `json_repair`, 다음으로 레거시 free-form 경로로 강등됩니다. 항목 상한은 배열 슬라이스(`completed[-5:]`, `key_decisions[-5:]`, `active_plan_notes[-20:]`, `evicted_refs[-20:]`)이며 Markdown 재파싱이 아닙니다.
- `need_update_system_prompt=True`(메인 에이전트만): 압축 후 시스템 프롬프트를 재구축 — 메모리 스토어를 다시 로드한 뒤 `build_system_prompt()` 호출 — 하여 `system_prompt` 키로 두 상태 레지스터에 기록합니다. 두 전달 경로(압축 직후, 안티-스래싱 게이트 경로)는 요청에 이미 동일한 내용의 `SystemMessage`가 있으면 주입을 건너뛰고 —— override도 새 `SystemMessage`도 만들지 않으며 —— 모델이 보는 프리픽스를 바이트 단위로 동일하게 유지합니다.
- **더 이상 영속화하지 않음:** 압축 경로는 MesMemory에 아무것도 쓰지 않습니다. 메시지 영속화는 각 모델 경계에서 `MessagePersistenceMiddleware`가 수행합니다; 기존 `compaction_persistence.py`의 버려진 프리픽스 플러시와 `_persist_discarded_messages_sync` / `_apersist_discarded_messages` 호출 지점은 삭제되었습니다.
- **압축 시점 메모리 리뷰:** `schedule_memory_review`(`summarization/background_reviews.py`)는 압축마다 **메모리 리뷰**만 디스패치하며, 넘기는 것은 **버려질** 메시지입니다——남길 사실이 거기에 있습니다. 기본 `cache_warm` 모드에서 `_execute_memory_review`는 그 슬라이스를 **원문 그대로** (`[tools][system prompt][discarded messages][review instruction]` 프리픽스를 재현하여), 해당 턴이 실제로 사용한 모델 구성(`_build_session_model`: 세션의 모델 오버라이드와 사고 변형, 또는 환경 기본값)으로 보내고, 세션 자신의 시스템 프롬프트와 도구 면도 재현합니다. 압축 절단은 **프리픽스 절단**이므로 `[도구][시스템 프롬프트][버려질 메시지][리뷰 지시]`가 메인 모델이 방금 처리한 요청 프리픽스를 그대로 재현합니다——제공자는 프리픽스 캐시에서 응답하고, 리뷰는 실제 원문을 읽으면서 캐시 읽기 가격만 지불하며, 새 입력은 지시 하나뿐입니다. `BACKGROUND_REVIEW_CONFIG["memory_review_mode"] = "digest"`는 먼저 접습니다(`digest_history`: 최근 24개는 원문, 이전은 한 줄로 절단)——캐시가 잘 안 듣는 제공자나 작은 윈도의 리뷰 모델용입니다. 가드는 여전히 두 겹입니다: 리뷰는 정확히 컨텍스트가 가장 가득 찬 순간에 실행되며, 넘겨받는 것은 버려질 슬라이스뿐(전체 대화는 결코 넘기지 않음)이고 턴을 막지 않습니다. BACKGROUND_REVIEW 레인의 fire-and-forget 작업으로 실행됩니다; 리뷰 락이 잡혀 있는 동안 압축은 디스패치를 완전히 건너뜁니다. 스킬 리뷰는 이 경로에 없습니다(플랜 완료 시 fork, 아래 참조).

**백그라운드 리뷰 서브에이전트** (`agent/fork.py`, 압축 파이프라인이 디스패치): 모두 같은 `build_fork_agent`(유일한 `create_agent` 호출)로 만들어지고 `fork_agent`가 BACKGROUND_REVIEW lane에서 실행합니다. 두 경로는 각각 다른 트리거·다른 모델·다른 도구 장벽을 가집니다:

- `_MEMORY_REVIEW_PROMPT`(메모리 리뷰): 압축 파이프라인이 발화하며 **해당 턴의 구성에서 재구축한 메인 모델**(`_build_session_model`, 위의 cache_warm 이음새)을 쓰고, 도구 면은 세션의 전체 면입니다; 그래프는 `[ForkToolGate(), ToolCallNormalize(), ToolGuardrails(), IterationBudget(90)]`를 지니며, `ForkToolGate`은 메타데이터에 `background_review: true`가 없는 도구를 거부하므로 리뷰가 **실행**할 수 있는 것은 마커된 집합(`memory`, `question`, 플랜 모드)뿐입니다. 전체 면은 프리픽스 캐시 일치를 위한 것이고, 게이트가 실행 장벽입니다. 스킬 3종은 **의도적으로 미마커**——여기서 스킬 리뷰가 일어날 수 없습니다.
- `_SKILL_REVIEW_PROMPT`(스킬 리뷰): **플랜 완료** 훅(`PlanContinuationEnforcer.aafter_agent` → `maybe_trigger_skill_review`)이 발화하며 **보조 모델**(`build_auxiliary_llm(temperature=0)` 기반 라이트 포크)을 쓰고 대화는 받지 않습니다. 도구 면은 `skill_list` / `skill_view` / `skill_manage`만이며 knowledge와 memory는 없습니다. `skills/auto`를 스냅샷하고 리뷰 후 runtime judge(`skill_review.judge_skill_update`)가 grounded / reusable / trigger / quality를 판정합니다. 거부되면 스냅샷으로 복원해 feedback과 함께 재시도하고, 소진되면 실패 마커를 기록하며 성공 fingerprint를 진행하지 않습니다. knowledge와 FACTS를 쓰지 않고 `handoff-tree.json`은 감사용으로 남깁니다.
- **스킬 리뷰 중복 제거:** `_detect_todo_all_complete`는 모든 todo가 `completed`/`cancelled`이고 플랜의 **스냅샷 지문**(`_plan_snapshot_hash`: id + content + status + plan_ref)이 마지막 **성공** 리뷰 후 `skill_review_snapshot_hash`에 저장된 값과 다를 때 발화합니다——완료된 todo의 제자리 수정은 재추출하고, 변하지 않은 플랜은 건너뛰며, 실패한 패스는 다음 완료 턴에 재시도합니다. 앞단 게이트: `BACKGROUND_REVIEW_CONFIG["skill_review_enabled"]`, `skill_review_lock`, 실행 중인 이벤트 루프.
- **압축 후 TODO 업데이트:** `compression_todo_update_enabled`(기본 활성)가 켜져 있고 이번 압축이 실제로 메시지를 버린 경우, 비동기 경로는 전용 백그라운드 리뷰 에이전트를 fire-and-forget으로 실행합니다(`_COMPRESSION_TODO_PROMPT`). 그 그래프는 파생 세션 키(`<id>::compression-todo` — `IterationBudget` / `ToolGuardrails` 상태가 메인 세션에 닿을 수 없음)로 동작하고, 도구 집합은 메타데이터가 붙은 `todo` 셤 하나뿐이며(`todo_update: True`, `ForkToolGate(allowed_metadata_key="todo_update")`가 허용) 메인 세션에 바인딩됩니다. 버려진 대화 슬라이스를 근거로 세션 TODO 목록을 대조해 실제로 끝난 항목은 `completed` / `cancelled`로, 근거가 있는 새 작업은 `pending`으로 추가하고 `todo`로 **전체** 목록을 되씁니다. 압축을 차단하거나 실패시키지 않으며, 세션별 `compression_todo_update_lock`이 중복 실행을 막고 동기 경로는 이벤트 루프가 있을 때만 스케줄합니다.

▶️ 전체 문서: [wiki/summarization/README.md](../../wiki/summarization/README.md) · [中文](../../wiki/summarization/README.zh.md) · [한국어](../../wiki/summarization/README.ko.md) · [日本語](../../wiki/summarization/README.ja.md)

> 예산 미들웨어의 클래스 기본값 `max_iterations`는 120입니다. _실제 등록된_ 값은 210(메인), 150(executor), 120(워커). 이 문서의 이전 버전은 예산 10이라고 주장했습니다 — 잘못된 정보였습니다.

### MaxTokensBoostMiddleware

**모듈:** `agent/middlewares/max_tokens_boost/core.py` · **클래스:** `MaxTokensBoostMiddleware(AgentMiddleware)`
**훅:** `wrap_model_call` / `awrap_model_call`

**도구 호출 잘림 복구**: 모델 호출이 `finish_reason == "length"`(OpenAI) /
`stop_reason == "max_tokens"`(Anthropic)로 반환되고 응답에 도구 호출이 포함되어
있으면 도구 호출 JSON 자체가 잘린 것입니다. 미들웨어는 `wrap_model_call` /
`awrap_model_call` 내에서 `max_tokens = base × 2^attempt`(상한 32768, 최대 3회
재시도)로 늘려 handler를 재호출하여 모델이 완전한 도구 호출 페이로드를 출력하게
합니다. base는 3계층으로 해석됩니다(첫 번째 양수 채택):

1. 호출 자체의 `request.model_settings["max_tokens"]` — 현재 호출의 실제 상한.
   호출이 더 높은 값으로 설정되어 있어도 재호출이 더 낮은 기본값에서 다시
   시작되지 않습니다;
2. 환경 변수 `MAIN_LLM_OUTPUT_MAX_TOKEN`(기본 8192);
3. 하드코딩된 기본값 8192.

잘린 중간 결과는 폐기됩니다 — agent 루프에는 최종
결과만 보이므로 잘린 내용이 checkpointer에 기록되지 않고, IterationBudget은
외부 모델 호출당 1회만 청구됩니다.

- **텍스트 전용 잘림**(도구 호출 없음)은 여기서 처리하지 않습니다 — 서비스 계층의
  `StreamTurn` 외부 루프(continuation HumanMessage 주입)가 담당합니다.
- **스트리밍 재호출 시 callbacks 제거**: 첫 호출의 잘린 토큰은 이미 클라이언트로
  전송되었으므로, 재호출 전에 `request.config["callbacks"]`를 제거하여 중복 출력을
  방지하고 `finally`에서 원래 callbacks를 복원합니다(예외 시에도). 스트리밍/
  비스트리밍 판단은 `StreamTurn.run()`이 세션별로 설정하는 `is_stream_turn`
  플래그를 읽습니다 — 자식 에이전트(ainvoke)는 이 플래그를 가지지 않으므로 항상
  비스트리밍 경로를 통과합니다.
- `_extract_ai_message`는 순수 `AIMessage` 결과와 `.messages`를 가진
  `ModelRequest` 형태 응답 객체를 모두 처리합니다.
- **추론(thinking) 예산 상호작용:** `MAIN_LLM_ENABLE_THINKING=true`이면
  `models/LLMs/main_llm.py::apply_thinking_budget`가 요청의 `max_tokens`를 미리
  `OUTPUT_MAX_TOKEN + 추론 예산`으로 부풀립니다(이 미들웨어와 `MAIN_LLM_OUTPUT_MAX_TOKEN`
  환경 변수 / 8192 기본값을 공유) — 따라서 레이어 1 부스트 base는 이미 추론 예산이
  부풀린 출력 상한에서 시작합니다.
- **서비스 계층 진단:** 스트림 실패 시 `server/service/stream/diag.py`가
  청크/바이트 수와 첫 청크까지의 시간을 집계해 재발생되는 예외에 요약을 덧붙입니다 —
  위의 미들웨어 수준 복구를 보완하는 관측성입니다.

### InvalidToolCallRepairMiddleware

**모듈:** `agent/middlewares/invalid_tool_call_repair/core.py` · **클래스:** `InvalidToolCallRepairMiddleware(AgentMiddleware)`
**훅:** `wrap_model_call` / `awrap_model_call`

**인자(JSON) 파싱에 실패한 도구 호출**을 구제합니다. `langchain_core`의
`default_tool_parser`는 그런 호출을 `AIMessage.invalid_tool_calls`에 넣고(`args`는 원본
문자열, `error=None`) `tool_calls`는 비워 둡니다——에이전트 루프는 `tool_calls`만 보고
라우팅하므로, "유일한 호출이 무효"인 메시지는 호출 없는 최종 답변으로 보여 **턴이 조용히
끝납니다**(평가 실행 `20261017_003529`: 모델의 `terminal` 호출은 셸 명령에 따옴표가
빠져 있었고, 턴은 14.7초 만에 종료되고 편집은 0건이었습니다. 그런데도 모델 자신의 본문은
"계속 확인하겠다"고 말하고 있었습니다).

`_build_middlewares`의 **마지막**에 등록됩니다——즉 `wrap_model_call`의 최내곽, 원시 모델
호출에 가장 가까운 위치입니다. 따라서 그래프 상태, checkpointer,
`MessagePersistenceMiddleware`가 모두 복구된 메시지를 봅니다. 모든 바깥 재시도
(LLMRetry / Summarization T4-T5)가 이 계층을 다시 통과하며, 복구는 멱등입니다.

- **복구(구문만, `repair.py`)**: 끝의 따옴표 없는 문자열 값
  (`{"commands": cd /repo && git log}`)은 **바이트 단위로 동일하게** 따옴표를 붙이고,
  꼬리 쉼표는 문자열을 인식해 제거합니다. 모호한 형태(중간 값이 따옴표 없음, 값이 `{` /
  `[` / `true` 같은 JSON 토큰으로 시작, 삼켜진 값 안에 `"k":` 형태 키가 존재)는 모두
  거부합니다. 복구된 호출은 원래 `id`/`name`을 유지한 채 `tool_calls`에 들어가므로,
  클라이언트가 이미 받은 `tool_start` 프레임이 실행 결과와 짝을 이루고 도구 카드가
  정리됩니다. 잘림형 실패(`finish_reason`이 `length` / `max_tokens`)는
  `MaxTokensBoostMiddleware`에 맡깁니다——거기서의 올바른 복구는 예산을 올린 재호출이지
  따옴표 보정이 아닙니다.
- **재전송(상한 있음)**: 복구가 실패하고 유효한 호출이 남지 않았을 때——턴이 끝나버리는
  유일한 형태——수정용 `HumanMessage`를 **이번 요청에만** 덧붙여 모델을 재호출합니다
  (`request.override`, state에 넣지 않고 영속화도 하지 않음). 상한은
  `INVALID_TOOL_CALL["resend_max_retries"]`(2, 0이면 비활성). 재전송 전에는
  `MaxTokensBoostMiddleware`와 같은 방식으로 스트리밍 callbacks를 제거하므로 복구된
  토큰이 두 번 전송되지 않습니다.
- **어떤 게이트도 우회하지 않음**: 복구된 호출은 여느 호출과 같이 `wrap_tool_call`
  체인 전체(ToolGuardrails / PathGuard / HITL / sandbox)를 통과합니다.
- **상시 켜짐, 두 체인**: `scaffolding._MAIN_REQUIRED`(프리셋-미들웨어 화면에서 잠금
  표시)와 `scaffolding._SUBAGENT_REQUIRED`(자식도 최내곽에 보유)의 일원입니다. 복구할 수
  없는 항목은 WARNING 로그(원본 args 미리보기는 `INVALID_TOOL_CALL["log_args_chars"]`로
  상한)와 `invalid_tool_call` trajectory 이벤트로 기록됩니다.

### ThinkingControlMiddleware

**모듈:** `agent/middlewares/thinking_control/core.py` · **클래스:** `ThinkingControlMiddleware(AgentMiddleware)`
**훅:** `wrap_model_call` / `awrap_model_call`

세션별 사고(thinking) 제어. 클라이언트 툴바 컨트롤(`PUT /sessions/thinking`)은
세션별 플래그를 상태 레지스터에 기록합니다. 본 미들웨어는 매 모델 호출마다 그
플래그를 (메모리 레지스터에서만 — 이벤트 루프 위에서 블로킹 I/O 없음) 읽고,
사용자가 명시적으로 선택한 경우 `request.model`을
`build_main_llm(thinking=..., thinking_level=...)`이 만든 대응 클라이언트
변형으로 교체합니다:

- 불리언 플래그 → 사고 온/오프 변형. 설정이 없으면 요청은 그대로 통과하며
  `MAIN_LLM_ENABLE_THINKING` 환경변수 기본값이 적용됩니다;
- **일곱 개 레벨 토큰**(`off` / `minimal` / `low` / `medium` / `high` /
  `xhigh` / `max`, 공유 `EXTENDED_THINKING_LEVELS` 열거) 중 아무거나 →
  명시적 레벨. 레벨은 이제 **선언적**입니다: `models/LLMs/reasoning_payload.py`가
  per-model 맵(pi 스타일 `thinkingLevelMap` + `thinkingFormat`)으로 해석하고
  모델이 실제로 받는 가장 가까운 레벨로 **클램프**합니다——클라이언트 피커는
  `GET /sessions/thinking`이 돌려주는 `levels` 목록으로 구동되므로, 지원하지
  않는 값은 애초에 전송되지 않습니다(옛 동작: 보내고 400으로 배움).
  `thinking_control_mode()`는 여전히 glm-5 시리즈에 `"levels"`, 그 외에는
  `"on_off"`를 보고합니다.
  세션은 **사용자 지정 wire 매핑**(`PUT /sessions/thinking/custom`:
  `{wire_field, wire_format, level_map, thinking_budgets?}`)을 가질 수 있습니다——내장
  형식이 다루지 못하는 제공자를 위한 탈출구입니다. 선언적 맵을 완전히 덮어쓰고, API
  경계에서 검증되며(소문자 점 경로, 영숫자 값, 최소 한 레벨 선언, 예산은 양수이고
  컨텍스트 창 미만), 다른 세션 단위 제어와 같이 park/promote되고, 모델 호출 변형과
  메모리 리뷰의 cache-warm 재구축 모두에 도달합니다. Anthropic에는 adaptive 분기
  (4.5+/4.6은 `thinking.type: "adaptive"` + `output_config.effort`, 이전 모델은 토큰
  예산)를 추가하고, Bedrock은 Claude(`additional_model_request_fields`)와
  GPT(`reasoning_effort`)를 모델명으로 분기하며, 사고 여유분은
  `REASONING_BUDGET["thinking_budgets"]`로 레벨별로 조정됩니다.

비활성화 사다리: 서버 기본값이 사고 켜짐인 게이트웨이에는 명시적 disable
페이로드가 필요하지만, 항상 사고하는 모델(glm-5 시리즈, 2026-09 실측:
glm-5.3-flash는 오류 코드 1210「该模型始终思考，不支持关闭思考」로 `disabled`를
거부)은 사고를 끌 수 없습니다. 그 거부 시 오프 요청은 최소 사고 레벨(`low`)로
한 번 재시도되고, 학습된 capability는 프로세스 내에 캐시되어 이후 오프 호출은
실패한 단계를 건너뜁니다. 변형 구축은 페일오픈(환경 기본 모델 사용)이며 변형은
호출 루프에서 상태별로 캐시됩니다.

쓰기 경로(`server/service/session/settings.py`)는 세션에 진행 중인
턴이 있을 때 변경을 거부합니다(`detect_state` 신호 + 입력 큐의 라이브 행,
큐의 세션 잠금 하). 진행 중인 턴이 도중에 모델 변형을 바꾸는 일이 없습니다.

### OutputRepetitionGuard와 RepetitionGuardWrapper

**모듈:** `agent/middlewares/output_repetition_guard/core.py` · **클래스:** `OutputRepetitionGuard(AgentMiddleware)`
**후크:** `before_agent` / `abefore_agent`, `wrap_model_call` / `awrap_model_call`

사후(事後)형 출력 반복 감지기로, `WARN → HALT` 에스컬레이션을 가집니다. `agent.middlewares.output_repetition_guard.core`에서 익스포트되며 `agent/middlewares/__init__.py`에서도 재익스포트됩니다. 메인 에이전트(호출별 인터셉트, 아래 래퍼의 보완)와 워커 파이프라인 **양쪽에** 등록됩니다.

메인 에이전트에서는 동일한 감지가 **`RepetitionGuardWrapper`**(`agent/wrapper/repetition_guard.py`)를 통해 수행됩니다. 이것은 컴파일된 그래프를 래핑하고, 스트림 수준에서 인터셉트하며(`ainvoke`의 사후 백스톱 포함), 같은 상태 키와 기본값을 재사용합니다. 두 등록 모두 `phantom_stream_guard=True`를 전달합니다.

**감지 계층**

- **호출 간 반복** — 가시 출력의 마지막 `_TAIL_CHARS = 500`자의 MD5를 롤링 히스토리(`_MAX_HISTORY = 30`)와 비교. `warn_after = 2`개의 동일 출력에서 WARN(`AIMessage`로 주의 환기), `max_identical_outputs = 3`에서 HALT — 종단 `AIMessage`와 스티키 정지 플래그를 반환.
- **단일 출력 내 반복**:
  - 문장/줄 중복률 > `internal_repeat_ratio = 0.6`(세그먼트 수 ≥ `internal_min_lines = 6`);
  - `char_run_min = 8`개 이상의 동일한 공백 아닌 문자 연속;
  - 2–10자의 짧은 구문이 ≥ 5회 반복.

  내부 경고는 라벨별로 세션당 1회만 발화합니다.

- `_MIN_CONTENT_LENGTH = 20`자 미만의 내용은 건너뜀. 도구 호출을 포함한 모델 응답은 통째로 건너뜁니다(도구 루프 후에 재점검).
- **추론 내용은 별도 추적**됩니다(`additional_kwargs`의 `reasoning_content` / `reasoning` / `reasoning_text`, 그리고 가시 내용에서 추출·제거되는 인라인 `<think>` / `<thinking>` / `<reasoning>` 블록).

**스트림 중간 차단**은 `RepetitionGuardWrapper`(`agent/wrapper/repetition_guard.py`)가 담당합니다: 그래프의 `astream`을 인터셉트하고 이 모듈의 내부 반복 검출기, 동일한 세션별 내부 경고 중복 제거 게이트, 공유 `_STREAM_WARNING` 문구를 재사용합니다.

**워커 클린업:** 자식 세션 종료 시 `SESSION_STATE_KEYS`(6개 키)가 `state_register_mem`에서 삭제됩니다.

### ContextLimitGuardWrapper

**모듈:** `agent/wrapper/context_limit.py` · **클래스:** `ContextLimitGuardWrapper`

`RepetitionGuardWrapper`와 같은 종류의 그래프 래퍼이며, 미들웨어가 **아닙니다**. `agent/core.py`는 플러그 가능한 레지스트리(`agent/wrapper/registry.py::apply_graph_wrappers`, 안쪽에서 바깥쪽으로)의 기본 래핑 체인을 적용하므로, 컴파일된 그래프는 `ContextLimitGuardWrapper(RepetitionGuardWrapper(graph))`가 됩니다 — ContextLimit은 반복 가드의 **바깥쪽**에 위치해 반복 필터링 전에 스트림 청크를 목격합니다. 미들웨어의 스트리밍 사각지대를 메웁니다: 미들웨어는 스트림 도중 청크를 볼 수 없고, 응답 후 오버플로 신호로는 컨텍스트를 소급 압축할 수 없습니다.

**방어 1 — 모델 호출 경계 강제 압축:** 실제 `usage_metadata` 입력/출력 토큰을 `messages` 청크에서 포착하고, 모델 호출 경계마다(`updates` 모드)와 스트림 종료 시, 현재 호출(`input_tokens` 단독)과 예측 뷰(`input + output`, 출력은 다음 호출의 입력이 되므로)를 모두 컨텍스트 윈도우의 `COMPRESSION_TRIGGER_RATIO`(80%)와 대조합니다. 임계값에 도달하면 Summarization의 강제 복구 키(`summarization_force_recovery`)를 `state_register_mem`에 기록하여, 다음 사전 점검이 쿨다운/시도 상한 안티스래싱 게이트에 막히지 않고 압축을 수행하게 합니다.

**방어 2 — 스트림 도중 출력 예산:** 누적된 모델 텍스트는 토크나이저가 필요 없는 CJK 인식 `estimate_text_tokens`로 추정하며(CJK 문자 `// 2`, 나머지 `// 4` — 순수 ASCII는 기존 `len // 4`로 퇴화), `check_interval = 20` 청크마다 점검합니다. 추정치가 윈도우의 `output_cut_ratio = 0.20`을 초과하면 이후 텍스트 청크는 클라이언트로 전달되지 않고(도구 호출 청크는 계속 통과), 대신 1회성 절단 마커(`"[System notice: the response exceeded the mid-stream output budget and was truncated.]"`)가 출력됩니다. 그래프 내부에는 여전히 완전한 `AIMessage`가 누적됩니다 — 잘린 꼬리가 바로 다음 압축 패스가 제거하는 대상입니다.

`ainvoke`는 그대로 위임합니다(비스트리밍 경로는 Summarization의 T1–T3 트리거가 이미 담당). 알 수 없는 속성은 내부 그래프에 위임됩니다. 생성자: `(inner, context_window, output_cut_ratio=0.20, check_interval=20)` — `context_window`는 `MAIN_LLM_MAX_TOKEN`으로, Summarization 트리거와 같은 소스입니다.

---

## 공유 상태 시스템

호출 간 모든 미들웨어 상태는 세션 단위로, 두 개의 레지스터와 타이머 레지스트리에 보관됩니다:

| 레지스터                                    | 백엔드                                | 비고                                                                                 |
| ------------------------------------------- | ------------------------------------- | ------------------------------------------------------------------------------------ |
| `state_register_mem` (`StateRegisterMeM`)   | 인메모리 딕셔너리                     | 휘발성. `_initialized` 가드로 프로세스 시작 시 1회만 리셋                            |
| `state_register_db` (`StateRegisterDB`)     | SQLite (`src/data/state_register.db`) | 재시작 후에도 유지. `clear_session` 미지원(`False` 반환), `get_all_session_ids` 제공 |
| `timer_call_register` (`TimerCallRegister`) | asyncio 타이머                        | `register(session_id, name, callback, args, minutes 1–60, execute_now=False)`        |

공통 인터페이스(`runtime/session/state_register.py`): `set_state`, `get_state`, `get_all_states`, `delete_state`, `clear_session`, `has_session`, `has_key`, `update_states`.

### 네임스페이스 컨벤션

| 키                                                                                                                                          | 소유자                                                                             | 레지스터 |
| ------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------- | -------- |
| `system_prompt`                                                                                                                             | system_prompt_injection / Summarization                                            | mem + db |
| `skill_review_fired`                                                                                                               | 플랜 완료 트리거 (PlanContinuationEnforcer → `summarization/background_reviews.py`)            | db       |
| `skill_review_snapshot_hash`                                                                                                                  | 플랜 완료 트리거——마지막으로 추출한 플랜의 지문 (id + content + status + plan_ref) | db       |
| `background_review_memory_lock`, `skill_review_lock`                                                                                    | 백그라운드 리뷰 fork (압축 메모리 리뷰 / 플랜 완료 스킬 리뷰)                                     | mem      |
| `iteration_budget`, `iteration_budget_used`                                                                                                 | IterationBudget                                                                    | mem      |
| `step_output_schema` | spawn lifecycle(run마다 쓰기/지우기) → StructuredOutputInjectMiddleware(읽기) | mem + db |
| `tool_guardrail_state`                                                                                                                      | ToolGuardrails                                                                     | mem      |
| `summarization_*` 키(압축 카운터, 무효 연속, 마지막 토큰/전략, 스킵 LLM 플래그, 복구 상태, 마지막 사용자 질문)                              | Summarization                                                                      | mem      |
| `heartbeat_iter`, `heartbeat_tool`, `heartbeat_stale`, `heartbeat_killed`, `heartbeat_skip`, `_last_heartbeat_iter`, `_last_heartbeat_tool` | HeartbeatStaleness                                                                 | mem      |
| OutputRepetitionGuard 키(`SESSION_STATE_KEYS`, 6개)                                                                                         | OutputRepetitionGuard / RepetitionGuardWrapper                                     | mem      |
| `llm_stale_streak`, `llm_fallback_index`                                                                                                    | LLMRetryMiddleware                                                                 | mem      |
| `_multimodal_trying_native`, `_multimodal_native_model`                                                                                     | MultimodalProcessor(기록) → LLMRetryMiddleware(소비)                               | mem      |
| `llm_content_filter_blocked`, `llm_content_filter_terminated`                                                                               | 스트림 계층(기록) → LLMRetryMiddleware(소비)                                       | mem      |
| `llm_partial_stream_stub`, `llm_partial_stream_cause`                                                                                       | 스트림 계층(기록) → LLMRetryMiddleware(소비)                                       | mem      |
| `summarization_force_recovery`                                                                                                              | ContextLimitGuardWrapper(기록) → Summarization(소비)                               | mem      |
| `hitl:` 접두사 키(`_STATE_PREFIX = "hitl"`)                                                                                                 | HumanInTheLoop                                                                     | mem      |

---

## 설정

### 환경 변수와 설정 노브

| 노브                                                | 위치                               | 효과                                                                                                                                                                                                        |
| --------------------------------------------------- | ---------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `MAIN_LLM_MAX_TOKEN`                                | `.env` → `models/LLMs/main_llm.py` | 메인 에이전트의 요약 트리거 = 이 값의 80%. `main_llm_context_window`와 `ContextLimitGuardWrapper.context_window`로도 전달. 200000 (200K) 이상이어야 합니다: token guard가 시작 및 그래프 구축 시 차단합니다 |
| `MAIN_LLM_OUTPUT_MAX_TOKEN`                         | `.env` → `models/LLMs/main_llm.py` | 출력 토큰 예산(기본 8192): MaxTokensBoost 부스트 base의 레이어 2, 추론 예산 부풀림이 더해지는 베이스                                                                                                        |
| `FALLBACK_LLM_{i}_{PROVIDER,NAME,API_KEY,API_BASE}` | `.env` → `build_fallback_chain()`  | `LLMRetryMiddleware`의 모델 폴백 체인 후보(i = 1…, 처음 `NAME`이 빠진 지점에서 중단)                                                                                                                        |

### 기능 설정 (`config/features/agent_side/`)

미들웨어 튜닝은 객체별 TypedDict 모듈에 있습니다 — 환경 변수는 위 표의 두 LLM 예산만 공급합니다. 이 계층이 소비하는 노브:

| 모듈                      | 노브                                                                                                                                                                                                              |
| ------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `iteration_budget.py`     | `main_agent_max_iterations=210`, `executor_max_iterations=150`, `explore_max_iterations=120`, `default_max_iterations=120`                                                                                           |
| `media_pipeline.py`       | `main_llm_native_multimodal="auto"`(`"true"` / `"false"` / `"auto"`, 그 외 값은 페일세이프 스킬 경로), `main_llm_silent_degradation_detection=True`, `max_media_bytes=20 MiB`, `multimodal_temp_retention_days=7` |
| `summarization.py`        | `compression_trigger_ratio=0.80` 및 `Summarization`과 `summarization/background_reviews.py`가 읽는 보존/시도/쿨다운/임계값 상수                                                                                               |
| `tool_result_eviction.py` | `enabled=True`, `evict_threshold_chars=20 000`, 미리보기 머리/꼬리 5줄, `human_evict_enabled=True`, `human_evict_threshold_chars=200 000`                                                                         |
| `tool_guardrails.py`      | ToolGuardrails 섹션에 나열된 병리 임계값과 복구 기본값                                                                                                                                                       |
| `heartbeat_staleness.py`  | `heartbeat_interval_minutes=1`, `stale_cycles_idle=7`, `stale_cycles_in_tool=20`                                                                                                                                  |
| `repetition_guard.py`     | `max_identical_outputs=3`, `warn_after=2`, `internal_repeat_ratio=0.6`, `internal_min_lines=6`, `char_run_min=8`, `tail_chars=500`, `max_history=30`                                                              |
| `max_tokens_boost.py`     | `base_max_tokens`(`MAIN_LLM_OUTPUT_MAX_TOKEN`, 기본 8192), `default_max_tokens=8192`, `max_cap=32 768`, `max_retries=3`                                                                                           |
| `llm_retry.py`            | `max_retries=10`, `base_delay=2.0`, `max_delay=60.0`, `jitter=0.3`, `stale_giveup_threshold=5`                                                                                                                     |
| `context_guard.py`        | `output_cut_ratio=0.20`, `check_interval=20`                                                                                                                                                                      |
| `subagent_infra.py`       | `completion_coalesce_enabled=True`(같은 플로우 완료 병합, 기본 켜짐)                                                                                                                                               |

> **관련되지만 독립적:** 도구별 타임아웃은 기능 레지스트리에 묶인 모듈 상수입니다(`config/features/agent_side/tools_timeouts.py`의 `TOOLS_TIMEOUTS`) — `WEB_SEARCH_TIMEOUT = 15`(`agent/tools/web/web_search.py`), `TERMINAL_TIMEOUT = 120`(`agent/tools/terminal/_internal/constants.py`), `PYTHON_REPL_TIMEOUT = 120`(`agent/tools/python_repl.py`, terminal의 기본값을 따르며 만료 시 자식 프로세스 kill). `TOOL_CALL_TIMEOUT_MINUTES`(기본 5)는 `sherry.jsonc` 설정으로 `config/sherry_settings.py`를 거쳐 설정 서비스에 노출되지만, **이를 소비하는 도구 실행 경로는 없습니다** — 유효한 타임아웃 노브가 아닙니다. 요약 파이프라인은 `config/features/agent_side/summarization.py`에서 상수를 읽습니다.

### 빌드 예제(발췌)

등록된 모든 미들웨어를 보여주지는 않습니다 — 전체 메인 에이전트 목록은 [미들웨어 체인](#미들웨어-체인)을 참조하세요.

```python
from langchain.agents import create_agent
from agent.middlewares import (
    system_prompt_injection,
    MultimodalProcessor,
    IterationBudget,
    ToolGuardrails,
    ToolCallNormalize,
    HeartbeatStaleness,
    HumanInTheLoop,
    HITLConfig,
    MaxTokensBoostMiddleware,
    Summarization,
)

agent = create_agent(
    model=main_llm,
    tools=tools,
    middleware=[
        system_prompt_injection,  # @dynamic_prompt: 시스템 프롬프트 주입
        MultimodalProcessor(),  # 멀티모달 입력 정규화
        IterationBudget(210),  # 턴 단위 호출 예산
        ToolGuardrails(),  # 실패 병리 감지
        ToolCallNormalize(),  # tool_use/tool_result 복구
        PathGuard(),  # 경로 인자 스크리닝
        HeartbeatStaleness(),  # 멈춘 턴 워치독
        HumanInTheLoop(HITLConfig()),  # 승인 게이트
        Summarization(  # 컨텍스트 압축 (안쪽, InvalidToolCallRepair 바깥)
            need_update_system_prompt=True,
            model=auxiliary_llm,
            main_llm_context_window=main_llm_max_tokens,
            trigger=[("tokens", int(main_llm_max_tokens * COMPRESSION_TRIGGER_RATIO))],
        ),
    ],
)
```

### 미들웨어별 파라미터

| 미들웨어                   | 파라미터                          | 기본값                                                                                        | 등록값                                            |
| -------------------------- | --------------------------------- | --------------------------------------------------------------------------------------------- | ------------------------------------------------- |
| `IterationBudget`          | `max_iterations`, `floor`          | `120`, `1`                                                                                   | `210`(메인, floor `210`) / `150`(executor, floor `120`) / `120`(워커, floor `120`) |
| `Summarization`            | `need_update_system_prompt`       | `False`                                                                                       | `True`(메인)                                      |
| `Summarization`            | `model`                           | 필수                                                                                          | `auxiliary_llm`                                   |
| `Summarization`            | `main_llm_context_window`         | 필수                                                                                          | `main_llm_max_tokens`                             |
| `Summarization`            | `trigger`                         | 필수                                                                                          | [미들웨어 체인](#미들웨어-체인) 참조              |
| `Summarization`            | `keep`                            | 필수                                                                                          | `("messages", 10)`(받아들이지만 미사용)           |
| `ToolGuardrails`           | `config: ToolCallGuardrailConfig` | 위 기본값                                                                                     | 기본값                                            |
| `HumanInTheLoop`           | `config: HITLConfig`              | 위 기본값                                                                                     | 기본값                                            |
| `HeartbeatStaleness`       | (기본)                            | 주기 1분, 아이들 7 / 도구 내 20                                                               | 기본값                                            |
| `OutputRepetitionGuard`    | (기본)                            | 3 / 2 / 0.6 / 6 / 8                                                                           | 기본값                                            |
| `MaxTokensBoostMiddleware` | (환경 변수)                       | base: 요청 `max_tokens` → `MAIN_LLM_OUTPUT_MAX_TOKEN`(8192) → 8192, 상한 32768, 3회 재시도    | 기본값                                            |
| `LLMRetryMiddleware`       | `config: LLMRetryConfig`          | `max_retries=10`, `base_delay=2.0`, `max_delay=60.0`, `jitter=0.3`, `stale_giveup_threshold=5` | 기본값 (+ `FALLBACK_LLM_*` 기반 `fallback_chain`) |

---

## 수명주기 및 데이터 흐름

### 단일 턴 (상세)

```
사용자 턴 도착
│
├─ before_agent (리스트 순서)
│   MultimodalProcessor → IterationBudget → ToolGuardrails → OutputRepetitionGuard
│   → HeartbeatStaleness → HumanInTheLoop → Summarization
│   · MultimodalProcessor  미디어를 저장한 뒤 설정 / 능력 캐시에 따라 네이티브 블록 유지 또는 스킬 힌트 주입
│   · IterationBudget  예산 카운터 리셋
│   · ToolGuardrails  턴 단위 가드 상태 리셋
│   · OutputRepetitionGuard  턴 단위 반복 상태 리셋
│   · HeartbeatStaleness  상태 키 리셋 + 1분 주기 하트비트 타이머 시작
│   · HumanInTheLoop  턴 단위 인터럽트 플래그 리셋
│   · Summarization  압축 카운터 리셋
│
├─ 루프: 모델 호출
│   ├─ before_model
│   │   · ContextEvictionMiddleware  마지막 거대 HumanMessage 태깅(P1-9)
│   │   · ToolCallNormalize  sanitize_tool_use_result_pairing + RemoveMessage 재작성
│   │   · SubagentCompletionDrainMiddleware  대기 중인 완료 캐리어 드레인
│   │   · TaskIntentMiddleware  작업 의도 / 계획 활성 스티어링(턴의 첫 호출)
│   ├─ wrap_model_call (최외곽 → 최내곽)
│   │   · system_prompt_injection  시스템 프롬프트 주입(데코레이터가 request.override 호출)
│   │   · MultimodalProcessor  auto 모드 전용: 미지원 미디어 블록을 텍스트 자리표시자로 교체(요청 복사본만)
│   │   · IterationBudget  1 소모. 소진 시 종단 AIMessage
│   │   · ContextEvictionMiddleware  퇴거된 인간 메시지를 미리보기로 교체(P1-9)
│   │   · OutputRepetitionGuard  호출별 반복 인터셉트
│   │   · MaxTokensBoostMiddleware  도구 호출이 잘렸을 때 재호출
│   │   · HeartbeatStaleness  kill됐으면 HeartbeatTimeoutError, 아니면 heartbeat_iter += 1
│   │   · LLMRetryMiddleware  서킷 브레이커 점검. 분류 기반 재시도 + 백오프. 폴백 /
│   │                        콘텐츠 필터 / 부분 스트림 스텁 플래그 소비
│   │   · Summarization  필요 시 히스토리 압축(비(非)LLM 전략 + 보조 LLM), 안티스래싱 카운터
│   ├─ LLM 응답
│   └─ after_model (역순; 영속화가 먼저)
│       · MessagePersistenceMiddleware  새 human/ai/tool 메시지를 MesMemory로 증분 플러시(워터마크 write-once)
│       · HumanInTheLoop  정책 점검. 필요 시 interrupt(). 차단 → 오류 ToolMessage
│
├─ 루프: 도구 호출 (호출별)
│   └─ wrap_tool_call
│       · ToolGuardrails  block/halt 사전 점검 → 실행 → 평가 → warn/block/halt
│       · ContextEvictionMiddleware  원본 결과를 퇴거/슬라이스된 뷰로 교체
│       · PathGuard  도구 실행 전에 트래버설 / 하드 거부 경로 인자 거부
│       · HeartbeatStaleness  kill됐으면 발생. heartbeat_tool 설정 후 반환 시 클리어
│       · HumanInTheLoop  승인 거부/타임아웃된 호출 거부
│       · MessagePersistenceMiddleware  반환된 ToolMessage를 즉시 영속화
│         (최내곽 wrap. HITL 거부는 우회하며 다음 경계에서 영속화)
│
└─ after_agent (역순)
    HeartbeatStaleness → MultimodalProcessor → PlanContinuationEnforcer
    · HeartbeatStaleness  하트비트 타이머 중지
    · MultimodalProcessor  mutil_temp 청소(7일 초과 / 숫자 아닌 파일명)
    · PlanContinuationEnforcer  미완료 todo가 남아 있으면 연속 프롬프트를 fire-and-forget으로 주입
    · (system_prompt_injection는 라이프사이클 후크를 구현하지 않습니다; 메시지 영속화는
       자체 after_model 후크에서 실행되고, 메모리 리뷰 / 스킬 리뷰 백그라운드 작업는 대신
       Summarization의 압축 경로 안에서 발화합니다.)
```

---

## 커스텀 미들웨어 작성

`AgentMiddleware`를 상속하고 필요한 후크만 오버라이드합니다(시그니처는 설치된 `langchain 1.3.9` 기준 — 상태 후크는 `(state, runtime)`, 래핑 후크는 `(request, handler)`를 받습니다):

```python
from langchain.agents.middleware import AgentMiddleware


class MyMiddleware(AgentMiddleware):
    """턴마다, 루프 전후로 1회씩 실행."""

    def before_agent(self, state, runtime):
        # 상태 업데이트 딕셔너리를 반환하거나 None
        return None

    def after_agent(self, state, runtime):
        return None

    def wrap_model_call(self, request, handler):
        # `request`를 검사/수정하고 `handler(request)`로 위임
        return handler(request)

    def wrap_tool_call(self, request, handler):
        return handler(request)
```

비동기 변형은 `a` 접두사 규약을 따릅니다: `abefore_agent`, `aafter_agent`, `awrap_model_call`, `awrap_tool_call` 등. 래핑 후크는 가볍고 부작용이 적게 유지하세요 — **모든** 모델/도구 호출에서 실행되며, 이 코드베이스에서는 첫 번째로 등록된 미들웨어가 최외곽 래핑 계층이 됩니다.

---

## 부록

### 파일 레이아웃

```
agent/middlewares/
├── __init__.py                  # 공개 익스포트
├── base.py                      # require_session_id / args_hash 헬퍼
├── llm_capability_cache.py      # 프로세스 수준 네이티브 멀티모달 능력 캐시
├── context_eviction/            # ContextEvictionMiddleware (P0-2/P2-4 + P1-9)
│   ├── __init__.py              # ContextEvictionMiddleware 익스포트
│   └── core.py                  # ContextEvictionMiddleware
├── system_prompt/               # @dynamic_prompt 시스템 프롬프트 주입
│   ├── __init__.py              # system_prompt_injection만 익스포트
│   └── core.py                  # system_prompt_injection + _get_and_reload_system_prompt
├── heartbeat_staleness/         # HeartbeatStaleness
│   ├── __init__.py              # HeartbeatStaleness 익스포트
│   ├── core.py                  # HeartbeatStaleness
│   └── loop_watchdog.py         # 프로세스 loop-liveness 와치독
├── humanInTheLoop/              # HumanInTheLoop + HITLConfig (자체 README 보유)
│   ├── __init__.py              # HumanInTheLoop, HITLConfig 익스포트
│   ├── types.py                 # 열거형 + 설정 데이터클래스 (_STATE_PREFIX = "hitl")
│   ├── detection.py             # 하드라인 / 위험 명령 패턴
│   ├── approval.py              # ApprovalPipeline
│   ├── approval_scope.py        # 영속 승인의 운영자 스코프 해석
│   ├── approval_store.py        # ToolApprovalStore (SRC_DIR/data/approvals.json, CAS)
│   ├── gates.py                 # WriteApprovalGate, InterruptManager, MCPElicitationConsent,
│   │                            # KanbanTriage, PairingStore, SlashConfirm
│   ├── strategies.py            # ToolApprovalHandler 분기 + ApprovalHandlerRegistry
│   └── core.py                  # HumanInTheLoop
├── iteration_budget/            # IterationBudget
│   ├── __init__.py              # IterationBudget 익스포트
│   └── core.py                  # IterationBudget
├── llm_retry/                   # LLMRetryMiddleware (LLMRetryConfig, FallbackCandidate, ContentFilterError 포함)
│   ├── __init__.py              # LLMRetryMiddleware만 익스포트
│   └── core.py                  # LLMRetryMiddleware, LLMRetryConfig, FallbackCandidate,
│                                # ContentFilterError
├── max_tokens_boost/            # MaxTokensBoostMiddleware (도구 호출 잘림 재호출)
│   ├── __init__.py              # MaxTokensBoostMiddleware 익스포트
│   └── core.py                  # MaxTokensBoostMiddleware
├── media_pipeline/              # MultimodalProcessor
│   ├── __init__.py              # MultimodalProcessor 익스포트
│   ├── core.py                  # MultimodalProcessor
│   ├── degradation.py           # 사일런트 열화 검출기(자기보고 실명)
│   ├── fallback.py              # 스킬 경로 폴백(미디어 힌트 + 요청 재작성)
│   ├── media_handlers.py        # 미디어 타입별 전략 + MediaPaths(크기 상한 포함)
│   ├── scrub.py                 # 요청 단위로 미지원 미디어 블록 스크럽
│   └── mixins.py                # BeforeAgentHooksMixin / AfterAgentHooksMixin (공유)
├── message_persistence/         # MessagePersistenceMiddleware
│   ├── __init__.py              # MessagePersistenceMiddleware 익스포트
│   ├── core.py                  # MessagePersistenceMiddleware (after_model / aafter_model)
│   └── prepare.py               # 영속화 배치 필터 + HITL 거부 재페어링
├── output_repetition_guard/     # OutputRepetitionGuard
│   ├── __init__.py              # OutputRepetitionGuard 익스포트
│   ├── core.py                  # OutputRepetitionGuard (__init__.py가 재익스포트)
│   ├── repetition_detectors.py  # 순수 반복 감지 프리미티브
│   └── repetition_state.py      # 세션 단위 반복 상태 헬퍼
├── path_guard/                  # PathGuard (도구 호출의 경로 인자 스크리닝)
│   ├── __init__.py              # PathGuard만 익스포트
│   └── core.py                  # PathGuard
├── structured_output_inject/    # StructuredOutputInjectMiddleware
│   ├── __init__.py              # exports StructuredOutputInjectMiddleware
│   └── core.py                  # StructuredOutputInjectMiddleware
├── subagent_completion_drain/   # SubagentCompletionDrainMiddleware
│   ├── __init__.py              # SubagentCompletionDrainMiddleware 익스포트
│   └── core.py                  # SubagentCompletionDrainMiddleware
├── summarization/               # Summarization
│   ├── __init__.py              # Summarization 익스포트
│   ├── core.py                  # Summarization
│   ├── compression.py           # 압축 적용: 컷오프 + 비-LLM 전략 파이프라인 (락 내 실행)
│   ├── overflow.py              # T1–T5 오버플로 라우팅 + provider 오류 복구 링
│   ├── summary_generation.py    # LLM 요약 프롬프트/체인/폴백 + 복구 컨텍스트 추출
│   ├── thrash.py                # 안티-스래싱 카운터, 쿨다운 기록, 열화 모니터
│   ├── state_aliases.py         # summarization 상태 키 단축 별칭 (StateKey 값)
│   ├── summarization_components.py # Summarization 공유 컴포넌트 (_FORCE_RECOVERY_KEY 등)
│   ├── compaction_lock.py       # SQLite 압축 락 (TTL, fail-open)
│   ├── media_offload.py         # 압축 시 인라인 미디어 오프로드
│   ├── background_reviews.py    # 분할된 리뷰 모듈의 재수출 facade
│   ├── _common.py               # 공용 텍스트/렌더링 도우미
│   ├── background_scaffold.py   # 공용 리뷰 agent 스캐폴드
│   ├── memory_review.py         # 압축 시점 메모리 리뷰 + consolidation
│   ├── session_end_salvage.py   # 세션 종료 메모리 salvage
│   ├── handoff_tree.py          # handoff 집계 + plan 컨텍스트
│   ├── skill_review_runner.py   # 플랜 완료 스킬 리뷰
│   ├── ptc_compile.py           # PTC replay 스크립트 컴파일
│   └── compression_todo.py      # 압축 후 todo 조정
│   ├── plan_context.py          # 스킬 리뷰의 활성 플랜 감지
│   └── summary_doc.py           # SummaryDoc 스키마 + 결정적 Markdown 렌더러
├── task_intent/                 # TaskIntentMiddleware
│   ├── __init__.py              # TaskIntentMiddleware 익스포트
│   └── core.py                  # TaskIntentMiddleware
├── reminder_catalog/            # DynamicReminderMiddleware(+ 리마인더 소스)
│   ├── __init__.py              # 내보내기 + 기본 소스 등록
│   ├── core.py                  # 카탈로그: register / resolve_injections / 예산
│   ├── dynamic.py               # before_model 훅
│   └── sources.py               # 주입 가능한 라이브 뷰
├── todo_continuation/           # PlanContinuationEnforcer
│   ├── __init__.py              # PlanContinuationEnforcer 익스포트
│   └── core.py                  # PlanContinuationEnforcer
├── tool_call_normalize/         # ToolCallNormalize
│   ├── __init__.py              # ToolCallNormalize 익스포트
│   └── core.py                  # ToolCallNormalize
├── tool_guardrails/             # ToolGuardrails
│   ├── __init__.py              # ToolGuardrails 익스포트
│   └── core.py                  # ToolGuardrails
└── README.md                    # 이 문서 (+ .zh / .ja / .ko 버전)

agent/wrapper/registry.py             # 순서 있는 플러그 가능 그래프 래퍼 체인
agent/wrapper/repetition_guard.py     # RepetitionGuardWrapper (이 패키지 바깥에 존재)
agent/wrapper/context_limit.py        # ContextLimitGuardWrapper (이 패키지 바깥에 존재)
```

### 익스포트 (`__init__.py`)

```python
from agent.middlewares import (
    Summarization,
    LLMRetryMiddleware,
    LLMRetryConfig,
    FallbackCandidate,
    ContentFilterError,
    OutputRepetitionGuard,
    MaxTokensBoostMiddleware,
    ToolGuardrails,
    ContextEvictionMiddleware,
    IterationBudget,
    system_prompt_injection,
    ToolCallNormalize,
    PathGuard,
    HeartbeatStaleness,
    MultimodalProcessor,
    HumanInTheLoop,
    HITLConfig,
    MessagePersistenceMiddleware,
    llm_capability_cache,  # 모듈: 프로세스 수준 네이티브 멀티모달 능력 캐시
)
# 공유 헬퍼도 익스포트됩니다: BeforeAgentHooksMixin,
# AfterAgentHooksMixin, require_session_id, args_hash.
# SubagentCompletionDrainMiddleware / TaskIntentMiddleware / PlanContinuationEnforcer
# 는 agent/core.py가 각 하위 모듈에서 임포트합니다 — 패키지는 재익스포트하지 않습니다.
```
