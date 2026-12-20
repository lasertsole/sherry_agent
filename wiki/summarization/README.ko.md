# 🗜️ 컨텍스트 압축: Summarization 미들웨어

[English](README.md) · [中文](README.zh.md) · **한국어** · [日本語](README.ja.md)

> 에이전트가 긴 대화를 모델의 컨텍스트 윈도우 안에 유지하는 방법: 다섯 개의 트리거 지점이 전체 라이프사이클(턴 시작 전, 모든 모델 호출 전, 모든 모델 응답 후, 프로바이더 오버플로 에러 시)을 감시하고, 순수 함수형 4-경로 라우터가 가장 저렴한 수리책을 고르며(큰 도구 결과와 과도하게 큰 도구 호출 인자를 먼저 잘라내고, 강제될 때만 AI 압축), 안티-스래싱 가드가 압축이 통제 없이 불어나는 일을 원천 차단합니다.

사실상의 기준(source of truth): `agent/middlewares/summarization/core.py`, `agent/middlewares/summarization/compression.py`, `agent/middlewares/summarization/overflow.py`, `agent/middlewares/summarization/summary_generation.py`, `agent/middlewares/summarization/thrash.py`, `agent/middlewares/summarization/state_aliases.py`, `agent/middlewares/summarization/plan_context.py`, `pub/func/message/overflow_router.py`, `pub/func/message/tool_result_ttl.py`, `pub/func/message/llm_error_classifier.py`, `pub/func/estimate_tokens.py`, `pub/func/message/tool_output_prune.py`, `pub/func/message/target_truncation.py`, `pub/func/message/tool_args_truncate.py`, `pub/func/message/turn_utils.py`, `config/features/agent_side/summarization.py`, `agent/middlewares/summarization/microcompact.py`, `agent/tools/compact_now.py`, `models/LLMs/provider_max_output.py`, 그리고 두 등록 지점 `agent/core.py`와 `agent/tools/subagent/spawn/core.py`. 이 문서의 모든 줄 번호와 상수는 해당 코드와 대조하여 검증했습니다.

## 목차

- [개요](#-개요)
- [트리거: 라이프사이클과 오버플로 라우팅](triggers/README.ko.md)
  - [🧭 라이프사이클: 다섯 개의 트리거 지점 (T1–T5)](triggers/README.ko.md#-라이프사이클-다섯-개의-트리거-지점-t1t5)
  - [🚦 4-경로 오버플로 라우팅 결정](triggers/README.ko.md#-4-경로-오버플로-라우팅-결정)
- [토큰 추정 (토크나이저 없음)](#-토큰-추정-토크나이저-없음)
- [출력 상한, Microcompact, 사용자 요청 압축](#-출력-상한-microcompact-사용자-요청-압축)
- [압축 내부](internals/README.ko.md)
  - [✂️ 트렁케이트 트랙: 예산 트렁케이션과 TTL 모듈](internals/README.ko.md#-트렁케이트-트랙-예산-트렁케이션과-ttl-모듈)
  - [🔁 컴팩트 트랙: `_apply_compression` 내부](internals/README.ko.md#-컴팩트-트랙-_apply_compression-내부)
  - [🖼️ 압축 시점 미디어 오프로드 (인라인 미디어 → 참조)](internals/README.ko.md#-압축-시점-미디어-오프로드-인라인-미디어--참조)
  - [📝 LLM 요약: 프롬프트, 체이닝, 폴백](internals/README.ko.md#-llm-요약-프롬프트-체이닝-폴백)
  - [🧱 정적 폴백 (LLM 없는 요약)](internals/README.ko.md#-정적-폴백-llm-없는-요약)
  - [📦 출력: 요약 메시지 쌍](internals/README.ko.md#-출력-요약-메시지-쌍)
  - [🛡️ 안티-스래싱 가드 매트릭스와 성능 저하 복구](internals/README.ko.md#-안티-스래싱-가드-매트릭스와-성능-저하-복구)
  - [🔄 시스템 프롬프트 갱신](internals/README.ko.md#-시스템-프롬프트-갱신)
  - [📌 등록 지점](internals/README.ko.md#-등록-지점)
- [설정 참조](#-설정-참조)
- [테스트](#-테스트)
- [⚠️ 정직함과 한계](#%EF%B8%8F-정직함과-한계)

## 🎯 개요

트리거 임계값은 `resolve_compression_threshold`가 계산하며, `MAIN_LLM_MAX_OUTPUT_TOKEN`이 설정되면 `window - max_output_tokens`, 아니면 `COMPRESSION_TRIGGER_RATIO=0.80`으로 폴백합니다.

`Summarization`(`agent/middlewares/summarization/core.py`, 클래스는 `core.py:234`)은 **처음부터 직접 구현한** `AgentMiddleware`입니다 — LangChain 내장 `SummarizationMiddleware`를 상속하지 **않습니다**. 에이전트 라이프사이클의 정확히 두 지점에만 훅을 겁니다:

- `before_agent` / `abefore_agent`(`core.py:399` / `core.py:403`) — **T1 사전 점검**
- `wrap_model_call` / `awrap_model_call`(`core.py:413` / `core.py:495`) — **T2 디스패치, T3 응답 후 재확인, T4/T5 에러 복구 링**

미들웨어 체인에서는 `LLMRetryMiddleware` 바로 안쪽에 놓이며, 그 안쪽을 감싸는 것은 `InvalidToolCallRepairMiddleware`뿐입니다——LLM에 가장 가까운 것은 그쪽입니다. 압축이 발동되면 히스토리는 항상 다음 모양이 됩니다:

```
HumanMessage("What did we do so far?")
AIMessage(<summary>, lc_source="summarization")
<recent turns preserved verbatim>
```

교체물이 Human/AI 쌍이기 때문에 모델은 연속된 같은 역할의 메시지를 절대 보지 못하고, 페어링 수리가 필요 없습니다.

등록 지점은 두 곳입니다:

| 사이트 | 트리거 | LLM | `need_update_system_prompt` |
| :--- | :------ | :-- | :-------------------------- |
| 메인 에이전트(`agent/core.py`) | `("tokens", resolve_compression_threshold(window, max_output, fallback_ratio=COMPRESSION_TRIGGER_RATIO)[0])` | `compression_llm`(`COMPRESSION_LLM_*`, 미설정 시 보조 모델) | `True` |
| 워커/서브에이전트(`agent/tools/subagent/spawn/core.py`) | `("messages", 40)` **또는** `("tokens", resolve_compression_threshold(window, max_output, fallback_ratio=COMPRESSION_TRIGGER_RATIO)[0])` | `auxiliary_llm` | `False`(기본값) |

둘 다 `main_llm_context_window=main_llm_max_tokens`(`MAIN_LLM_MAX_TOKEN`에서 유래)를 전달합니다.

### 요약 입력 필터링

요약기는 reminder 계층의 오래된 스냅샷을 보지 않습니다.
`_filter_summary_messages`는 (a) 직전 요약 쌍
(`lc_source="summarization"`)과 (b) source가 `compress_exclude`를 선언한
카탈로그 reminder(기본값: plan mode, todo, TaskFlow, boulder, project
instructions, 디렉터리 알림）를 제거합니다. 이 내용은 주입된
턴의 스냅샷이며 다음 턴에 live state에서 다시 파생되므로 요약에서는 노이즈입니다.
`continuity_context`는 `compress_exclude=False`를 선언해 남습니다. 태그 도입 전에
주입된 오래된 reminder에는 키가 없어 기존 동작을 유지합니다.

직렬화기는 `pub.func.message.classify.is_user_message`가 참일 때만
HumanMessage를 `[User]`로 표시합니다 — `metadata.origin == "user"`에 대한
긍정적이고 fail-closed인 검사입니다. 남은 `compress_exclude=False` reminder는
`[Continuity]`, 그 밖의 주입 HumanMessage(workspace notice, continuation
지시, 서브에이전트 완료 알림, task-intent steering, cron 결과)는
`[System notice]`입니다. 정적 fallback과 `_latest_human_eviction_ref`도 같은
검사를 사용하므로 주입 캐리어가 요약의 Goal이나 최신 사용자 요청이 될 수
없습니다.

도구 결과는 제한된 발췌만 유지합니다. 메인 에이전트 세션은 최대 2000자(1800자 + 잘림 표식)를 유지하고, `:subagent:` / `:swarm:` 세션은 단계 진행이 자체 todo 목록에 미러링되므로 한 줄 80자 요약만 유지합니다. `_create_summary()`와 `_acreate_summary()`는 `session_id`를 `_serialize_for_summary`로 전달합니다. handoff 필드와 `SummaryDoc.success_steps` / `failed_branches`는 todo 목록이 다루지 않는 정보이므로 변경되지 않습니다.

## 🪙 토큰 추정 (토크나이저 없음)

`pub/func/estimate_tokens.py`(230행)는 의도적으로 토크나이저 없이 결정론적으로 동작하며, 3단계 폴백을 가집니다:

- **T1 — API 보고 사용량:** 마지막 `AIMessage`가 `usage_metadata`를 가지면(또는 호출자가 `reported_tokens`를 명시하면) `estimate_messages_tokens`가 그 값을 그대로 반환합니다 — provider의 실측값이 모든 로컬 추정을 단축합니다;
- **T2 — CJK 인식 휴리스틱:** `estimate_text_tokens`는 텍스트를 CJK 문자(`// CHARS_PER_TOKEN_CJK = 2`)와 나머지(`// CHARS_PER_TOKEN = 4`)로 나누고, 감지에는 `pub.func.cjk.count_cjk`를 재사용합니다;
- **T3 — 레거시 `len // 4`:** 별도 코드 경로가 아니라 `count_cjk(text) == 0`일 때의 T2 퇴화 케이스입니다 — 따라서 순수 ASCII 추정치는 기존 숫자와 정확히 일치합니다.

```python
tokens = (cjk chars // CHARS_PER_TOKEN_CJK)   # CHARS_PER_TOKEN_CJK = 2
       + (other chars // CHARS_PER_TOKEN)     # CHARS_PER_TOKEN = 4
# 메시지 단위: str content → 텍스트 추정
#           + Σ tool_call name/args 문자 + tool_call_id 문자
# 리스트 content → 블록 단위: 텍스트 블록은 텍스트, 미디어 블록은
#   유형별 고정 비용, 알 수 없는 블록은 보수적 미지 비용
```

content가 **리스트**이면 블록 단위로 세고, 리스트 전체를 JSON 직렬화하지 않습니다: 텍스트 블록은 텍스트로 추정하고, 미디어 블록(`image_url` / `audio_url` / `video_url` / `audio_bytes` / `video_bytes`, 또는 `data:` 페이로드를 담은 임의 블록)은 `TOKEN_ESTIMATION`의 고정 비용 —— `tokens_per_image_block = 85`, `tokens_per_audio_block = 256`, `tokens_per_video_block = 1024` —— 을, 알 수 없는 블록은 `tokens_per_unknown_block = 85`를 받습니다. 제거된 JSON 경로는 5 MB base64를 약 125만 토큰으로 세어 이미지 한 장으로 압축을 발화시켰습니다; 이 고정값은 모델 없이는 실제 토큰 수를 도출할 수 없는 미디어의 보수적 대체값입니다. `str` content와 `None`은 그대로이고, 순수 텍스트 리스트는 연결된 텍스트와 같은 추정치를 냅니다.

`pub/func/message/estimate_msg_tokens.py`는 이제 같은 헬퍼들의 하위 호환 re-export입니다. 빠르고, 실행 간 안정적이며(같은 입력 → 같은 숫자 → 재현 가능한 테스트), 의도적으로 보수적으로 근사합니다. 트리거/예산 경로의 어떤 것도 모델 토크나이저에 의존하지 않습니다.

## 🧢 출력 상한, Microcompact, 사용자 요청 압축

### provider별 출력 상한
`MAIN_LLM_MAX_OUTPUT_TOKEN` / `AUXILIARY_LLM_MAX_OUTPUT_TOKEN`(`.models`)은 요청당 출력 상한을 컨텍스트 윈도우와 분리합니다. 비어 있으면 필드를 보내지 않고(provider 기본값), 설정값은 8192(8K) 이상이어야 하며 boot, `built_agent()`, 서브에이전트 spawn, 모델 구성, `PUT /models-config` 저장 시 검증됩니다. `models/LLMs/provider_max_output.py`가 provider를 `init_chat_model`이 받는 키워드로 매핑합니다: OpenAI 호환 / Azure / Anthropic은 `max_tokens`, OpenAI o 시리즈/gpt-5는 `max_completion_tokens`, Google/Vertex와 Responses 계열은 `max_output_tokens`. 알 수 없는 gateway에는 필드를 보내지 않습니다. thinking 예산 기반은 설정 시 이 상한을 사용합니다.

### 유효 컨텍스트 윈도우
`_effective_context_window()` = `ctx - min(max_output, ctx)`. 보존 예산(`_calculate_preserve_budget`)과 overflow 예산(`_usable_budget`)이 이를 사용하므로 명시적 출력 상한을 초과 예약하지 않습니다. 미설정이면 reserve는 `0`이고 기존 공식은 바이트 단위로 동일합니다.

### Microcompact
`microcompact.py`는 `_run_non_llm_strategies` 끝에서 실행됩니다. 상호 배타적인 두 트리거(ZCode 동등): **time_based** — 마지막 assistant 완료 후 `MICROCOMPACT_IDLE_THRESHOLD_MINUTES (60)`를 넘게 유휴(타임스탬프는 session별 `state_register`의 `SUMMARIZATION_LAST_ASSISTANT_COMPLETED_AT`에 저장, 모델 호출 성공 때마다 갱신, `0`이면 비활성); 또는 **token_pressure** — token >= `min(auto_threshold * 0.9, auto_threshold - 2000)`. 둘 다 해당하면 시간 트리거가 우선합니다. 둘 다 같은 정리 함수를 쓰며, metadata에서 `compactable`을 선언한 오래된 도구 결과를 `[Old tool result content cleared]`로 바꾸고, 최근 5개 메시지는 유지하며, 미디어/이미 정리된 결과는 건너뛰고, 절감이 256 token 미만이면 그 회차를 버립니다. LLM 호출이 없고 `ToolMessage` 페어링 필드는 유지합니다.

T2에 두 번째 독립 유휴 진입점이 추가되었습니다. 이전에는 `microcompact.py`의 `time_based` 정리는 전체 토큰 압력 압축 파이프라인 안에서만 실행되어, 세션이 유휴 상태여도 토큰이 임계값 미만이면 사실상 데드 코드였습니다. 새로운 `_idle_microcompact` / `_aidle_microcompact` 헬퍼는 두 T2 경로에 연결됩니다: `_before_call_dispatch` / `_abefore_call_dispatch`의 끝(토큰 압력 4-route 판정과 legacy trigger 판정이 모두 반환된 뒤이므로, 임계값 초과 턴은 전체 압축 경로를 타고 유휴 정리가 겹치지 않습니다)과 `_CALL_GATED` 분기(anti-thrash 쿨다운이나 턴당 상한이 선제 압축을 억제할 때)입니다. 유휴 정리는 LLM을 호출하지 않고 anti-thrash 장부 기록도 하지 않는 순수 로컬 작업이므로 gated 경로에서도 실행됩니다. `_CALL_SKIP` 경로는 사용자가 명시적으로 건너뛴 경우이므로 제외됩니다.

헬퍼는 `resolve_time_based_trigger(last_assistant_completed_at=<per-session stamp>)`로 유휴를 판정하고, `tools_by_name=self._tools_by_name(request)`, `auto_compact_threshold=self._calculate_preserve_budget(session_id) * 2`, `last_assistant_completed_at=<per-session stamp>`를 전달해 `maybe_local_microcompact`를 호출합니다. 오래된 compactable 도구 결과만 marker로 바꾸며 LLM 호출도 요약 경계 추가도 없습니다. `saved <= 0`이면 원래 request를 반환합니다. `tools_by_name` 전달은 필수입니다 — 넘기지 않으면 `_is_compactable`이 모든 결과를 건너뛰어 `saved`가 항상 0이 됩니다(no-op); 성공 시 `request.override(messages=updated)`를 반환합니다. system prompt와 최근 5개 메시지는 바이트 단위로 동일하게 유지되므로, marker로 바뀐 오래된 결과 구간을 제외하고 접두사 캐시가 살아 있습니다. `MICROCOMPACT_IDLE_THRESHOLD_MINUTES`는 `60`으로 유지되며(`0`으로 설정하면 이 분기를 비활성화), `_LAST_ASSISTANT_COMPLETED_KEY`는 `overflow.py`가 모델 호출 성공 때마다 `time.time()`로 기록합니다.

### 사용자 요청 압축
메인 도구 `compact_now`가 `SUMMARIZATION_COMPACT_REQUESTED`를 기록합니다. 다음 모델 호출의 T2 디스패치가 trigger `USER`로 한 번 압축하고 anti-thrash를 우회하며 `{trigger: user_requested, phase: standalone_turn}`을 기록합니다. 도구이며(사용자가 요청할 때 모델이 호출), 클라이언트 `/compact` 명령이 아닙니다.

### ModelDownshift
session 모델 profile은 `context_window`(클라이언트 descriptor의 십진 문자열, 백엔드 sanitizer가 검증)를 선언할 수 있습니다. `_session_context_window(session_id)`가 그 윈도우를 보존/overflow 예산에 사용하므로 더 작은 모델로 전환하면 다음 pre-request 검사에서 압축합니다. compact 이벤트에는 `reason=model_downshift`가 붙습니다. 선언이 없으면 env 윈도우를 유지합니다.

### Phase 및 reason 관측성
모든 compact 경로는 trajectory `compact` 이벤트를 하나 발행하며 `phase`(`standalone_turn` / `pre_request` / `post_response` / `reactive` / `mid_turn`), `reason`(`context_limit` / `provider_overflow` / `user_requested` / `model_downshift`), 그대로인 `trigger`(`T1`–`T5` / `USER`), `messages_before`, `messages_after`, `route`를 담습니다. T1/T2/T3/사용자 요청은 `_finish_compact`를 공유하고 T4/T5 forced-recovery는 `_finish_forced_recovery`에서 기록하므로 라벨이 실제 트리거에서 파생되어 드리프트하지 않습니다.

## ⚙️ 설정 참조

모든 임계값은 `config/features/agent_side/summarization.py`(SUMMARIZATION TypedDict)에 있습니다. ◆ 표시 상수는 살아있는 코드 경로가 소비합니다; ○ 표시 상수는 정의 또는 임포트는 되지만 살아있는 경로는 **소비하지 않습니다**("정직함과 한계" 참조).

| 상수 | 값 | 소비 위치 |
| :------- | :---- | :------------- |
| `COMPRESSION_TRIGGER_RATIO` ◆ | `0.80` | `decide_route`의 하드 오버플로 밴드; T3 압력 게이트; 두 트리거 절을 구성 |
| `PREEMPTIVE_TRUNCATE_RATIO` ◆ | `0.70` | `decide_route`의 소프트 오버플로 밴드 |
| `COMPRESSION_RESERVE_TOKENS` ◆ | `16_000` | `_usable_budget`(overflow.py:168): 윈도우 − 예비량 |
| `TRUNCATE_BUDGET_RATIO` ◆ | `0.60` | 트렁케이트 트랙 예산 = usable × 0.60 (overflow.py:219) |
| `MIN_TOOL_RESULT_TOKENS_TO_TRUNCATE` ◆ | `200` | `find_truncatable_tool_results`의 후보 하한 |
| `TRUNCATABLE_RECENT_SKIP` ◆ | `6` | 최신 메시지는 절대 트렁케이트 불가 (페어링 마진) |
| `MAX_OVERFLOW_RETRIES` ◆ | `3` | T4/T5 강제 복구 상한 (단일 공유 카운터) |
| `OVERFLOW_CLIP_ENABLED` ◆ | `True` | P1-2 LLM 없는 테일 클립 마스터 스위치 |
| `OVERFLOW_CLIP_MAX_REMOVE` ◆ | `10` | 클립 1회당 스텁 처리하는 꼬리 메시지 상한 |
| `OVERFLOW_CLIP_MIN_KEEP` ◆ | `5` | 트랜스크립트 하한: 이 수 이하면 클립하지 않음 |
| `MAX_COMPRESS_ATTEMPTS_PER_TURN` ◆ | `3` | 턴당 선제 압축 상한 |
| `COMPACTION_COOLDOWN_ROUNDS` ◆ | `3` | 실제 compact마다 무장되는 쿨다운 |
| `MIN_PRESERVE_TOKENS` ◆ | `2_000` | 보존 예산 하한; 윈도우가 없을 때의 예산 |
| `MAX_PRESERVE_TOKENS` ◆ | `15_000` | 보존 예산 상한 |
| `PRESERVE_RATIO` ◆ | `0.25` | 보존 예산 = 윈도우의 25% |
| `PRUNE_PROTECT_TOKENS` ◆ | `40_000` | 프루닝: 최신 도구 출력 토큰 보존량 |
| `PRUNE_MIN_REDUCTION_TOKENS` ◆ | `5_000` | 프루닝: 적용 최소 수익 |
| `TARGET_TRUNCATE_RATIO` ◆ | `0.5` | 타깃 트렁케이트: 현재 토큰의 50%로 수축 |
| `MIN_OUTPUT_CHARS_TO_TRUNCATE` ◆ | `500` | 타깃 트렁케이트: 자격 기준 |
| `MAX_TOOL_OUTPUT_TOKENS` ◆ | `500` | 타깃 트렁케이트: 출력당 상한 |
| `MIN_ARGS_CHARS_TO_TRUNCATE` ◆ | `500` | 도구 인자 트렁케이트: 자격 기준 (JSON 직렬화된 인자 길이) |
| `MAX_TOOL_ARGS_CHARS` ◆ | `2_000` | 도구 인자 트렁케이트: 인자당 상한 |
| `AGGRESSIVE_TRUNCATE_TOKENS` ◆ | `250` | 공격적 백스톱 절단 길이 (도구 결과와 도구 호출 인자) |
| `SUMMARY_TOTAL_MAX_TOKENS` ◆ | `4_000` | 요약 메시지 문자 상한 |
| `CONTENT_HEAD_RATIO` / `CONTENT_TAIL_RATIO` ◆ | `0.3` / `0.3` | 모든 머리/꼬리 보존 (요약과 TTL 트렁케이션) |
| `DEGRADATION_NO_TEXT_THRESHOLD` ◆ | `3` | 강제 복구 전 빈 응답 수 |
| `MAX_RECOVERY_ATTEMPTS` ◆ | `2` | 성능 저하 복구 예산 |
| `MAX_TOTAL_COMPRESSION_ATTEMPTS` ◆ | `5` | 거버너: 세션 시도 상한 |
| `INEFFECTIVE_THRESHOLD` ◆ | `2` | 거버너: 연속 무효 → LLM 스킵 |
| `MIN_EFFECTIVENESS_PCT` ◆ | `0.05` | 거버너: 토큰 축소 유효성 |
| `PROTECTED_TOOLS` ◆ | `{"memory", "skill_view", "skill_list"}` | 모든 축소 전략에서 면제 |
| `MICROCOMPACT_ENABLED` ◆ | `True` | microcompact 마스터 스위치 |
| `MICROCOMPACT_KEEP_RECENT_TOOL_RESULTS` ◆ | `5` | 최근 N개 메시지는 압축하지 않음 |
| `MICROCOMPACT_IDLE_THRESHOLD_MINUTES` ◆ | `60` | 유휴 시간 트리거 |
| `MICROCOMPACT_MIN_TOKEN_SAVINGS` ◆ | `256` | 이 절감량 미만이면 회차 폐기 |
| `MICROCOMPACT_THRESHOLD_RATIO` ◆ | `0.9` | auto threshold 대비 토큰 압력대 |
| `MICROCOMPACT_BUFFER_TOKENS` ◆ | `2_000` | 압력대가 남기는 여유 |
| `MICROCOMPACT_COMPACTABLE_TOOLS` ◆ | 9개 도구 이름 | 이 결과만 압축 |
| `LAST_TURN_RATIO_THRESHOLD` ◆ | `0.5` | 마지막 턴 압축 게이트 |
| `COMPLETED_MAX_ITEMS` / `KEY_DECISIONS_MAX_ITEMS` / `CRITICAL_CONTEXT_MAX_ITEMS` ◆ | `5` / `5` / `3` | FIFO 섹션 상한 |
| `ACTIVE_PLAN_NOTES_MAX_ITEMS` / `EVICTED_REFS_MAX_ITEMS` ◆ | `20` / `20` | 문서 배열 상한(계획 노트 / 퇴출 포인터) |
| `FILE_OPS_LIST_MAX_CHARS` ◆ | `900` | 파일 작업 래칫 목록 상한 |
| `CHARS_PER_TOKEN` / `CHARS_PER_TOKEN_CJK`(추정기) | `4` / `2` | 결정론적 토큰 추정 제수(비 CJK / CJK); `config/features/agent_side/token_estimation.py`에 정의 |
| `TOKENS_PER_IMAGE_BLOCK` / `TOKENS_PER_AUDIO_BLOCK` / `TOKENS_PER_VIDEO_BLOCK` / `TOKENS_PER_UNKNOWN_BLOCK`(추정기) | `85` / `256` / `1024` / `85` | 멀티모달 content 리스트의 블록별 고정 비용 —— base64는 절대 텍스트로 세지 않음; `config/features/agent_side/token_estimation.py`에 정의 |
| `PRUNE_TTL_SECONDS` | `300` | TTL 만료 지평 — TTL 트리오만 소비 (오늘날 테스트 전용) |
| `TTL_REGISTRY_MAX_ENTRIES` | `512` | TTL 최초 관찰 레지스트리 한계 (오늘날 테스트 전용) |
| `SUMMARY_TRIM_TOKENS` ○ | `12_000` | 설정에 정의되지만 절대 읽히지 않음 |
| `AUTO_CONTINUE_PROMPT` ○ | — | 설정에 정의되지만 절대 읽히지 않음 |
| `DEGRADATION_MONITOR_COUNT` ○ | `5` | 정의됨, 임포트되지 않음 |
| `FILE_OPS_SECTION_MAX_CHARS` ○ | `2_000` | 정의됨, 임포트되지 않음 (실제 사용되는 것은 900자 목록 상한) |

## 🧪 테스트

| 스위트 | 케이스 | 커버 |
| :---- | :---- | :----- |
| `tests/pub/func/message/test_overflow_router.py` | 29 | `compute_pressure` / `find_truncatable_tool_results` / `decide_route` 밴드, 후보 규칙, 안정적 라우트 문자열 |
| `tests/pub/func/message/test_tool_result_ttl.py` | 28 | 제자리 트렁케이션, 페어링 불변식, 비어 있지 않은 플레이스홀더, 레지스트리 한계, 예산 트렁케이션 |
| `tests/pub/func/message/test_llm_error_classifier.py` | 75 | 413 상태, 텍스트 힌트, 7개 substring + 25개 provider 오버플로 패턴, NON_OVERFLOW 제외, Cerebras bodyless, cause 체인 깊이, 읽기 전용 보장 |
| `tests/models/test_provider_max_output.py` | 15 | provider 필드 매핑, Responses 하한, 8K 업무 하한, 알 수 없는 gateway 건너뛰기 |
| `tests/agent/middlewares/test_preserve_budget_with_output_reserve.py` | 5 | 유효 윈도우, 보존/가용 예산, 압력대, reserve 클램프 |
| `tests/agent/middlewares/test_microcompact.py` | 7 | token/유휴 트리거, 최근 유지, 미디어/정리됨 건너뛰기, 최소 절감, 킬 스위치 |
| `tests/agent/middlewares/test_microcompact_time_trigger.py` | 12 | 유휴 우선순위, 주입 가능 시계, 멱등 공통 정리, session별 스탬프, 모듈 상태 없음 |
| `tests/agent/middlewares/test_idle_microcompact_entry.py` | 12 | T2 유휴 진입점, gated 경로, LLM 없음, 접두사 캐시, 중첩 방지 |
| `tests/agent/tools/test_compact_now.py` | 4 | 큐 플래그, 세션 없음 거부, T2 USER 디스패치 |
| `tests/agent/middlewares/test_phase.py` | 9 | T1-T5/USER가 기대하는 phase+reason 도출; 알 수 없는 트리거는 폴백 |
| `tests/agent/middlewares/test_trajectory_phase.py` | 6 | `_finish_compact`(T1/T2/T3/USER)와 `_finish_forced_recovery`(T4/T5)가 기존 필드를 유지하고 phase/reason 추가 |
| `tests/agent/middlewares/test_model_downshift.py` | 4 | session `context_window`가 예산을 구동; compact 이벤트 reason=model_downshift; override 없으면 context_limit |
| `tests/pub/func/message/test_pub_func_message_tools.py` | 26 | 프루닝 / 타깃 트렁케이트 / 턴 유틸리티에 도구 인자 트렁케이트 추가: 머리+꼬리 형식, 작은 인자 스킵, 확보량 클램프, 보호 도구, 최근 스킵, 페어링 및 무변경 |
| `tests/pub/func/message/test_read_file_slice.py` | 12 | read_file 복구 가능 슬라이스: 원본 경로 + 1-based 이어읽기 offset 안내, 행 스킵 없음, 절대 페이지 번호, 일반 마커 바이트 동일, 보호 / 예산 내 / 폴백 경로 |
| `tests/config/test_num_contract.py` | 46 | 상수 계약 (워치독 `CONTRACT_NAMES`가 문서화된 모든 노브 커버) |
| `tests/pub/func/message/test_overflow_clip.py` | 21 | P1-2 순수 클립: 꼬리 배치 감지, max_remove/min_keep/enabled 게이트, 토큰 목표, 마커 보존(P0-2 포인터, P2-4 안내), no-op 멱등성, 페어링 불변식 |
| `tests/agent/middlewares/test_summarization_overflow_clip.py` | 9 | P1-2 미들웨어 통합: T1/T2 LLM 없는 클립, 불충분 클립 퇴화, 킬 스위치, T4/T5 클립 후 재시도와 클립→압축 퇴화, 동기/비동기 패리티, 새니타이저 불변 |
| `tests/agent/middlewares/test_compression_comprehensive.py` | 54 | 12개 클래스: T2 소프트 오버플로, T2 쿨다운, T2 음성/무작동, 동기/비동기 패리티, T1 사전 점검, 라우트 결정, T3 트리거/3형태/음성 이중, T4/T5 복구, 전체 안티-스래싱 매트릭스, 전체 분기 패리티, 체이닝 요약 필터링 |
| `tests/agent/middlewares/test_compression_media_offload.py` | 12 | 압축 시점 인라인 미디어 오프로드: 쓰기 + 포인터, 내용 해시 중복 제거, 디코드/쓰기 실패 플레이스홀더, 보존 윈도우 미디어 불변, 동기/비동기 패리티, `evicted_refs` 수집 |
| `tests/agent/middlewares/test_license_invalidation.py` | 11 | 읽기 라이선스 무효화: 요약에 버려진 `read_file`은 라이선스를 잃고(이후 `write_file` 거부), 보존 꼬리의 읽기는 유지, 최신 읽기 규칙, 부분 중첩, `patch_file` / append 무영향, 재읽기로 재발급, 동기/비동기 패리티, fail-open |
| `tests/pub/func/test_estimate_tokens_media.py` | 22 | 블록 단위 멀티모달 추정: 유형별 고정 비용, 5 MB base64 회귀, 미디어를 숨긴 미지 블록, `str` / `None` / 빈 리스트 / 순수 텍스트 경계 |
| `tests/agent/middlewares/test_summary_message_filtering.py` | 6 | 체이닝 요약 필터링: 이전 쌍을 직렬화된 대화에서 제거, 일반/빈/다중 쌍 입력, 마커 없는 레거시 human 보존, async `_acreate_summary` 미러 |
| `tests/agent/middlewares/test_summary_doc.py` + `test_summary_doc_middleware.py` | 50 | 구조화 요약: schema 강제 변환, 렌더링 왕복 + 바이트 안정 + 섹션 순서, 코드층 cap + 주석, latest request 그대로, json_mode/json_repair/free-form 3티어, prior-doc JSON 체이닝, 레거시 MD 전환, 퇴출 포인터 수집·승계 |
| `tests/agent/middlewares/test_summary_active_plan.py` | 20 | Part 1: 계획 활성 판정(state/todo 소스, 전체 완료 게이트, fail-open), 최초/업데이트 프롬프트 양 경로 주입, 체인 압축을 넘는 노트 상속/추가/cap/클리어, latest request 그대로 + 퇴출 포인터, 다중 메시지 연속 발송 |
| `tests/agent/middlewares/test_compression_e2e_static.py` | 18 | 6개 엔드투엔드 시나리오 + 3개 오버플로 카운터 회귀 테스트 × 2 등록 순서, 정적 폴백 압축, 제로 네트워크 |
| `tests/agent/middlewares/test_summarization_trigger.py` | 3 | 등록 계약(테스트 고정 윈도우): `MAIN_LLM_MAX_TOKEN = 65 536` → 트리거 임계값 `52 428`; 저토큰 통과 |
| `tests/agent/middlewares/test_summary_prefix_semantics.py` | 15 | 안티 고스트 불변식: reference-only 접두사, 최신 사용자 메시지 우선, 주제 중복, 역신호, 비지시적 섹션 제목, 정적 폴백, turns-as-DATA, 시간 앵커, 축어 사용자 메시지 앵커 + 압축 간 승계 |
| `tests/agent/middlewares/test_summarization_comprehensive.py` | 143 | 레거시 딥 스위트: 절단점/예산, FIFO 상한, 폴백, 프루닝/타깃 트렁케이트, 성능 저하 |
| `tests/agent/middlewares/test_e2e_summarization.py` | 7 | 전체 그래프 밀폐 e2e: 실제 `create_agent` 체인 (주 모델 캡처 스텁, 보조 모델 실패 스텁)이 정적 폴백 경로를 유도; 제로 네트워크, 윈도우 32 000 (축소), MAIN_LLM 설정 누락 시 스킵 |
| `tests/agent/middlewares/message_persistence/` | 31 | 경계 + 도구 반환 증분 플러시: 각 메시지 정확히 1회, 경계 넘어 중복 없음, 영속 워터마크로 재시작 리플레이 시 행 수 불변, 동기 + 비동기 훅, session_id 부재 시 건너뜀, HITL 거부 페어 재장착, 필터 의미론; 추가로 T1/T2/T3 압축 경로의 제로 쓰기 증명과 요약 쌍(양쪽 절반)의 제로 쓰기 증명 |
| `tests/agent/middlewares/test_compression_background_reviews.py` | 2 | 압축 시점 백그라운드 리뷰 디스패치: memory review + skill review이 compact 경로에서 발화, 컷 없는 압축은 아무것도 디스패치하지 않음 |
| `tests/context_engine/store/test_persisted_message_ids.py` | 3 | 영속 워터마크 저장소: 멱등 마킹, 세션 격리, 세션 삭제 시 정리, 빈 입력 no-op |
| `tests/context_engine/store/test_interrupt_marker_approach.py` | 11 | 마커 의미론: 요약 쌍은 이후 압축에서도 생존; FACT C 픽스처 (윈도우 26 000 → usable 10 000, 트렁케이트 라인 7 000) |

전체 프로세스 격리 스위트(`uv run python tests/run_tests_split.py`)는 CI에서 통과합니다. 정확한 그룹별 합계는 runner가 출력합니다.

## ⚠️ 정직함과 한계

- **ModelDownshift는 전환 시점 훅이 아니라 다음 pre-request 검사에서 실행됩니다.** 모델 override(context window 포함)는 턴 경계에서 반영되고, 이어지는 T1/T2가 더 작은 윈도우를 보고 필요하면 압축합니다.
- **Microcompact가 LLM 요약을 앞지를 수 있습니다.** 오래된 도구 결과 정리만으로 이력이 보존 예산 아래로 내려가면 compact 경로가 건너뛰어지고 memory review도 실행되지 않습니다(메시지가 버려지지 않았기 때문).
- **`compact_now`는 도구이며 클라이언트 명령이 아닙니다.** 사용자가 요청할 때 모델이 호출하며, 입력창에 `/compact` 명령은 없습니다.
- **꼬리 보존은 예산 기반이며 메시지 개수가 아닙니다.** 보존 예산은 `PRESERVE_RATIO` × 윈도우를 [2 000, 15 000]으로 클램프하고 라우터의 `TRUNCATABLE_RECENT_SKIP` 마진을 더한 것입니다. 생성자는 `keep` 인자를 받지 않습니다.
- **미사용 설정 키.** `SUMMARY_TRIM_TOKENS`, `AUTO_CONTINUE_PROMPT`, `DEGRADATION_MONITOR_COUNT`, `FILE_OPS_SECTION_MAX_CHARS`는 `SUMMARIZATION` TypedDict에 정의되지만 소비자가 없고 `summarization/core.py`에서 임포트되지도 않습니다. 실제로 쓰이는 절단 키는 토큰 단위의 `MAX_TOOL_OUTPUT_TOKENS`, `AGGRESSIVE_TRUNCATE_TOKENS`, `SUMMARY_TOTAL_MAX_TOKENS`이며, 문자 단위 레거시 키는 호환/테스트 전용입니다.
- **TTL 레지스트리는 프로덕션에 연결되어 있지 않습니다.** `record_first_seen` / `select_expired` / `truncate_expired`(및 `PRUNE_TTL_SECONDS`, `TTL_REGISTRY_MAX_ENTRIES`)는 테스트만 소비합니다; 미들웨어는 오직 `truncate_to_budget`만 사용합니다. `agent/` 전역 grep에서 TTL 트리오의 프로덕션 호출 지점은 발견되지 않습니다. 레지스트리는 또한 휘발적입니다(인메모리, `tool_call_id` 키, 재시작 시 소실).
- **남아 있지만 비활성인 코드.** `_preemptive_check`(overflow.py:148)와 `_preemptive_truncate`(compression.py:420)는 참조 전용입니다: 이들이 구현하는 2-밴드 선점에 도달하는 프로덕션 호출 지점은 없습니다.
- **추정기는 토크나이저가 아니라 3단계 토크나이저프리 휴리스틱입니다.** API 보고 사용량이 있으면 T1이 반환하고, T2는 CJK 인식 휴리스틱(CJK 문자 `CHARS_PER_TOKEN_CJK = 2`, 나머지 `CHARS_PER_TOKEN = 4`), T3의 레거시 `len // 4`는 T2의 순수 ASCII 퇴화 케이스입니다. 의도적으로 결정론적(재현 가능한 테스트, 안정적 예산)입니다; `CHARS_PER_TOKEN_CJK = 2`는 중국어가 4가 아닌 1–2자/토큰에 가까움을 반영합니다.
- **보고된 사용량이 이기는 곳.** T3만이 보고된 사용량 기반 트리거입니다(`compute_pressure`는 max를 취함). T1/T2 라우트 결정은 추정 기반입니다(추정치 + 시스템 프롬프트 오버헤드만); 레거시 `_check_trigger` 절 폴백은 `max(로컬 추정치, 보고값)`을 사용합니다.
- **T3는 반환되는 응답을 절대 바꾸지 않습니다.** T3 디스패치의 지속 효과는 도구 결과의 제자리 트렁케이션(메시지 객체는 그래프 상태와 공유됨)과 안티-스래싱 장부 기록뿐입니다; T3 compact 라우트의 `request.override`는 로컬이며 원본 응답이 항상 반환됩니다. T3 본문 전체가 fail-open입니다.
- **T4/T5는 설계상 안티-스래싱 매트릭스를 우회합니다** — 그것이 "강제"의 요점입니다. `MAX_OVERFLOW_RETRIES (3)`(T4/T5 단일 공유 카운터, 턴마다 리셋) 초과, 또는 강제 압축 단계 자체의 실패 시, 원본 프로바이더 예외가 전파됩니다(절대 삼켜지지 않고, 절대 압축 에러로 대체되지 않음).
- **압축은 fail-open입니다.** `_apply_compression` 내부의 어떤 예외도 로그되고 삼켜집니다; 턴은 압축되지 않은 히스토리로 진행됩니다.
- **정적 폴백은 휴리스틱입니다.** 키워드 기반 결정/완료 분류와 원시 도구 인자에서의 경로 추출은 최선의 노력입니다; 섹션 골격은 보장되지만 콘텐츠 품질은 아닙니다.
- **구조화 티어가 `json_mode`인 이유는 설정된 엔드포인트가 그것을 요구하기 때문입니다.** `glm-5.3-flash`(openai 호환)는 `with_structured_output`의 함수 호출을 내보내지 않아 기본 function-calling 티어가 Pydantic 파싱 오류가 됩니다; `_structured_runnable`은 `method` 인자를 받지 않는 프로바이더를 위해 인자 없는 호출로 물러서고, 나머지는 `json_repair`와 free-form 티어가 덮습니다. 코드층 cap과 렌더러가 출력 형태를 보장합니다.
- **`_SUMMARY_PREFIX`/`_SUMMARY_SUFFIX`/`<summary>` 태그/`lc_source="summarization"`은 하중을 지지는 정확한 문자열입니다.** 이후 턴의 체이닝(`_extract_previous_summary`), 프루닝 정지 조건, 테스트 스위트 전체가 이들을 문자 그대로 매칭합니다 — 함부로 다시 표현하지 마십시오.
