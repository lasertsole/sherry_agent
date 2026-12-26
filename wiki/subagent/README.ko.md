# 🧩 서브에이전트 설계: 두 역할 축, 권한 가드, 계층화된 완료 게이트

[**English**](README.md) · [中文](README.zh.md) · **한국어** · [日本語](README.ja.md)

> 이 문서는 [서브에이전트 시스템 README](../../agent/tools/subagent/README.ko.md)의 설계 계층 자매편입니다. 후자는 런타임과 API 레퍼런스——spawn 파이프라인 단계, 레지스트리 상태 기계, announce 전달, 도구 schema, 전체 설정 표——입니다. 이 페이지는 역할 모델, spawn 권한 가드, 4계층 완료 게이트 스택 뒤의 설계 불변식을 서술하고 각 계층이 받아들이는 실패 모드를 명시합니다.

사실 출처: `agent/tools/subagent/**`(`types/`, `capabilities/`, `roles/`, `spawn/`), `agent/tools/taskflow/evidence_collector.py`, `agent/tools/taskflow/self_eval.py`와 `agent/tools/taskflow/tools/`, `agent/middlewares/subagent_completion_drain/`, `agent/middlewares/structured_output_inject/`, `config/features/agent_side/`. 아래의 모든 진술은 해당 코드에 대해 검증되었습니다.

## 목차

- [개요](#-개요)
- [두 개의 역할 축](#-두-개의-역할-축)
- [기능 역할: 정의, 로딩, 작용](#-기능-역할-정의-로딩-작용)
  - [정의 파일](#-정의-파일)
  - [페일오픈 로더](#-페일오픈-로더)
  - [역할이 결정하는 것](#-역할이-결정하는-것)
- [spawn 권한 가드](#-spawn-권한-가드)
- [완료 판정기와 goal loop](#-완료-판정기와-goal-loop)
- [하위 에이전트 핸드오프](#-하위-에이전트-핸드오프phase-1)
- [계층화된 완료 게이트](#-계층화된-완료-게이트)
- [다른 하위 시스템과의 관계](#-다른-하위-시스템과의-관계)
  - [합성 집계](#-합성-집계)
- [설정](#-설정)
- [테스트 맵](#-테스트-맵)
- [한계](#-한계)

## 🎯 개요

파견된 worker는 서로 다른 두 질문에 대한 두 개의 직교하는 답으로 설명됩니다:

1. **누가 spawn할 수 있고, 무엇을 제어하는가?**——**깊이 역할**(`SubagentSessionRole`). 중첩 깊이에서 도출되며 spawn 권한과 제어 범위를 단독으로 결정합니다.
2. **어떤 종류의 worker인가?**——**기능 모드**(`FunctionalRole`: `executor` / `explore`)라는 두 값 런타임 라벨입니다. 두 모드는 하나의 시스템 프롬프트, 전체 도구면, 모델 패밀리(`SUBAGENT_LLM_*`)를 공유하며, 모드는 실행 시 executor 전용 도구를 게이트하고 태스크 메시지에 라벨을 붙입니다.

완료는 그다음 자식 실행에서 부모 턴까지 바깥으로 쌓인 네 개의 상시 켜진 계층으로 검증됩니다: 자식 실행의 완료 판정기와 goal loop, TaskFlow 단계 판정기, `taskflow(action="finish")` 흐름 게이트, 그리고 부모 턴의 완료 drain 프로그램 게이트. 두 역할 축과 게이트 스택이 이 페이지의 주제입니다. API 세부는 [모듈 README](../../agent/tools/subagent/README.ko.md)에 있습니다.

### 🧱 불변식

완료 게이트는 기본 활성화이며 `COMPLETION_JUDGE["enabled"]`와 `EVIDENCE_RECONCILIATION["enabled"]`가 마스터 스위치입니다.

1. **두 축은 결코 합쳐지지 않는다.** 기능 역할은 spawn 권한을 부여할 수 없고, 깊이 역할은 도구 허용 목록이나 프롬프트를 바꿀 수 없습니다. 모든 spawn에서 둘이 합성됩니다.
2. **`executor`가 기본 모드입니다.** 기능 역할 힌트가 없으면 자식은 `executor`로 해석되어 공유 듀얼 모드 정의를 로드합니다. 이전 이름 `general` / `researcher` / `librarian`은 `executor` / `explore`로 정규화됩니다.
3. **spawn 권한은 두 번 깊이로 게이트된다**——조립 시점(도구 정책 교집합)과 호출 시점(도구 자체의 권한 검사).
4. **역할 파생은 홉 단위 허용 목록이며 체인을 순회하지 않는다.** 전문화된 부모는 자기 역할에 더해 `SPAWN_ALLOWED_CHILD_ROLES` 항목이 나열한 읽기 전용 확장을 spawn할 수 있습니다. 불변식은 단일 홉(허용되는 부모 이외의 자식은 쓰기 능력을 가져서는 안 됨)이며, 이것이 조상 순회 없이 다단계를 안전하게 만드는 이유입니다.
5. **완료 게이트는 상시 켜져 있다.** 스택 어디에도 활성/비활성 스위치가 없으며 입력은 예산과 판정 기준뿐입니다.
6. **페일오픈은 모델 오류, 파싱 불가능한 출력, 이용 불가능한 조회에만 적용되며 부정적 판정에는 결코 적용되지 않는다.** 파싱된 `RETRY`, `BLOCK`, 실패한 증거 행은 여전히 차단합니다.
7. **자식 컨텍스트는 항상 격리된다.** 자식은 자신의 빈 메시지 목록에서 시작하고 부모 트랜스크립트를 상속하지 않으며, 이를 바꾸는 모드도 없습니다.
8. **완료 캐리어는 주장이지 검증된 결과가 아니다.** 부모 턴이 받는 것은 자식의 자기 보고입니다. 세션에 통과 증거가 없으면 drain 게이트가 필수 검증 메시지를 덧붙입니다.

## 🧭 두 개의 역할 축

| 축 | 해석 출처 | 결정하는 것 |
|----|-----------|-------------|
| **깊이 역할**(`SubagentSessionRole`) | 중첩 깊이 | spawn 권한, 제어 범위 |
| **기능 모드**(`FunctionalRole`) | 명시 힌트 → `agent_id` 일치 → 설정 기본값 | 역할 전환 메시지, 실행 시 도구 게이트, 공유 LLM/도구면 |

**깊이 역할.** `resolve_subagent_capabilities(depth, max_depth)`는 깊이 `0`을 `MAIN`과 `ControlScope.CHILDREN`으로, `depth >= max_depth`를 `LEAF`와 `ControlScope.NONE`으로, 그 사이를 `ORCHESTRATOR`와 `CHILDREN`으로 매핑합니다. 권한 판정의 유일한 술어는 `can_spawn_children(role)`이며 `MAIN`과 `ORCHESTRATOR`에만 참입니다. 깊이 자체는 먼저 실행 레코드에서, 다음으로 세션 키의 `:subagent:` 등장 횟수에서 해석됩니다(`get_subagent_depth`). `max_spawn_depth` 기본값은 `2`, 하드 상한도 `2`입니다.

**기능 모드.** `_resolve_functional_role(hint, agent_id)`는 명시 힌트(알 수 없으면 경고 후 다음으로, 이전 이름은 마이그레이션), `agent_id` 이름, 설정된 `default_functional_role`, 마지막으로 `EXECUTOR` 순으로 시도합니다. 동봉 `executor` 정의는 공유 듀얼 모드 프롬프트이며 `explore`는 같은 정의의 별칭입니다. 모드는 자식 상태 레지스터(`FUNCTIONAL_ROLE`)와 별도의 내부 역할 전환 HumanMessage(내용 `[Mode: EXECUTOR]` / `[Mode: EXPLORE]`, metadata의 `provenance="role_switch"`와 `run_mode`)에 기록되며, 압축 요약에서는 제외됩니다. 태스크 HumanMessage는 순수 태스크 내용(`origin="user"`, `subagent_task=true`)만 유지합니다.

두 축은 여전히 직교합니다: 깊이 1의 `explore`는 spawn 가능한 `ORCHESTRATOR`(모드 봉쇄 적용)이고, 깊이 상한의 `executor`는 spawn 불가능한 `LEAF`입니다.

## 🧰 기능 역할: 정의, 로딩, 작용

### 📄 정의 파일

내장 정의는 패키지 안에 추적·배포 가능한 형태로 `agent/tools/subagent/roles/definitions/<name>/AGENTS.md`에 실려 있습니다. 선택적 사용자 재정의(미추적)는 `workspace/subagent_roles/<name>/AGENTS.md`에 둘 수 있습니다. 해석 순서는 **재정의 → 패키지 기본값 → 없음**이며 재정의 디렉터리 이름은 설정 가능합니다. 각 파일은 YAML frontmatter(`name`, `description`, `model_tier`, `tools`)와 자식 프롬프트에 덧붙는 markdown 본문을 가집니다. `tools: inherit`는 "모든 도구"로 해석되고, 알 수 없는 `model_tier`는 `inherit`로 폴백합니다.

| 모드 | 용도 | 유효 LLM 티어 | 공유 도구면 / 강제 |
|------|------|----------------|----------------------|
| `executor` | 기본 worker. 쓰기 가능한 구현과 명령 실행. 읽기 전용 `explore` 자식을 추가 spawn 가능 | `auxiliary` | 전체 자식 도구면: `read_file`, `write_file`, `patch_file`, `terminal`, `python_repl`, `execute_code`, `todo`, 코드 인텔리전스/LSP, ast-grep, spawn, 협업 |
| `explore` | 읽기 전용 코드베이스·웹 조사 | `auxiliary` | 같은 등록면. `SubagentToolRoleGate`가 `write_file`, `patch_file`, `python_repl`, `execute_code`, 쓰기 `lsp_rename(dry_run=False)` / `lsp_format(write=True)` 거부 |

이전 이름은 입력 경계에서 정규화됩니다: `general` → `executor`, `researcher` / `librarian` → `explore`. 동봉 정의는 공유 듀얼 모드 `executor` 하나(`explore` 별칭)이며 `workspace/subagent_roles/<mode>/AGENTS.md` 재정의는 가능합니다.

**공유 도구면과 실행 시 게이트.** 두 모드 자식 모두 ast-grep `ast_grep_search` / `ast_grep_rewrite`, tree-sitter 코드 인텔리전스 제품군(`explore`, `callers`, `callees`, `impact`, `path`, `semantic_code_search`), LSP 도구 9개(`lsp_hover` 포함), `execute_code`(PTC), spawn 도구, opt-in 협업 도구를 받습니다. 도구 metadata는 `subagent_roles`(`["executor"]`, `["executor", "explore"]`, 생략 = 둘 다)를 선언합니다. `SubagentToolRoleGate`(child binding 4, ToolGuardrails 앞)가 상태 레지스터에서 현재 모드를 읽어 거부 시 현재 모드와 적응 역할을 오류에 포함합니다. 두 모드는 프롬프트와 모델 설정을 공유해 프리픽스 캐시를 동일하게 유지하며, 각 실행은 별도 역할 전환 HumanMessage로 `[Mode: EXECUTOR]` / `[Mode: EXPLORE]`를 전달하고 태스크 메시지 안에는 라벨을 넣지 않습니다.

**LLM 패밀리.** `SUBAGENT_LLM_*`가 두 모드 공용의 유일한 모델 패밀리입니다. 이전 역할별 환경 변수(`EXECUTOR_LLM_*` / `RESEARCHER_LLM_*` / `LIBRARIAN_LLM_*` / `EXPLORE_LLM_*`)는 마이그레이션 폴백으로만 읽습니다.
공유 도구 면에는 LSP 도구 9개가 모두 포함됩니다: `lsp_goto_definition`, `lsp_find_references`, `lsp_workspace_symbol`, `lsp_call_hierarchy`, `lsp_rename`, `lsp_diagnostics`, `lsp_format`, `lsp_status`, `lsp_hover`.

### 🛡️ 페일오픈 로더

`load_role_definition(role)`은 후보 경로를 순회하며 처음 존재하는 파일을 파싱하고, 모든 실패에서 `None`을 반환합니다: 파일 없음, frontmatter 누락 또는 미종료, frontmatter가 매핑이 아님, `tools` 값 무효, 파일 읽기 불가. 파싱 실패마다 경고가 기록되며 호출자는 `None`을 공유 EXECUTOR 정의로 취급합니다. 로더가 페일오픈인 대상은 *모델, 파일, 파싱* 문제뿐이며——망가진 정의가 특권 있는 정의로 바뀌는 일은 결코 없습니다. `load_all_role_definitions()`는 결과를 프로세스 내에 캐시합니다. 워크스페이스 재정의를 편집한 뒤에는 `invalidate_role_cache()`를 호출하세요.

### ⚙️ 역할이 결정하는 것

**LLM 선택.** 세션 모델 프로필(executor)이 최우선이며 자식의 `max_output_tokens`(기본 8192)도 보유합니다. 다음 명시적 `model_override`, 다음 설정된 `SUBAGENT_LLM_*` 패밀리, 다음 역할 `model_tier`, 마지막 깊이 역할(ORCHESTRATOR → 메인 LLM, LEAF → 보조 LLM) 순입니다. 두 모드는 같은 리졸버와 모델 설정을 씁니다.

```text
세션 모델 프로필(executor, 자체 max_output_tokens, 기본 8192)
  └─► 명시적 model_override
        └─► 설정된 SUBAGENT_LLM_* 패밀리
              └─► 기능 역할 model_tier("auxiliary")
                    └─► 깊이 역할(ORCHESTRATOR → 메인 LLM, LEAF → 보조 LLM)
```

**시스템 프롬프트.** 두 모드는 같은 듀얼 모드 `executor` 정의를 로드해 `## Your Role`에 역할 줄을 더하고 정의 본문을 `## Role Instructions`로 덧붙이며, 태스크 비의존 정적 절에 `## Task Tracking`을 포함합니다(2단계 이상은 반드시 `todo`, 완료 시 `done`, 압축 후 재읽기, EXPLORE 모드에서는 확인/미확인 파일과 심볼도 추적). 시스템 프롬프트는 모드 비의존이고 바이트 안정적이며, 모드 라벨은 별도 역할 전환 HumanMessage에만 두고 시스템 프롬프트나 태스크 메시지에는 두지 않습니다. `SubagentPromptContext(has_todo_tool=False)`로 도구가 없는 호출자의 절을 끌 수 있습니다. 태스크 비의존 정적 절에는 `## Notes (private model-only state)`도 포함되어 세션 범위 `notes` / `notes_inspect` 도구(가상 경로, 파일당 1 MB 상한, 사용자에게 공개 금지)를 설명합니다.

**도구 정책.** 두 모드 모두 등록된 전체 자식 도구면을 받습니다. spawn별 `extra_tools`는 추가되며 무조건 `main_only` 메타데이터 게이트와 `SubagentToolRoleGate` 실행 판정을 받습니다. `todo`는 `scope=both`로 두 모드 모두 사용 가능합니다. 두 모드는 프라이빗 `notes`(write/append)와 `notes_inspect`(read/search/list) 도구도 받습니다. 노트는 `APP_HOME/plan_notes/<session>/`에 영속화되며 압축 후 4 KB 스레드 힌트로 재주입됩니다.

**압축.** 요약 미들웨어는 역할 전환 메시지(내부 제어 신호)를 요약에서 제외하고 그 `run_mode` 메타데이터는 모드 전환 추적에만 사용하며, 현재 run 모드의 전체 내용을 요약하고 다른 모드 AIMessage 도구 호출은 `[MODE executed: names — details omitted]`로 접고 다른 모드 ToolMessage는 건너뜁니다. 따라서 같은 세션을 공유하는 EXPLORE 단계에 쓰기 도구 노이즈가 재주입되지 않습니다.

**스킬 가시성.** 자식 도구에는 `caller_scope` 옆에 `metadata["caller_role"]`(`executor` / `explore`)이 찍힙니다. `skill_list`와 `skill_view`는 frontmatter `roles: [...]`에 해당 모드가 없는 스킬을 숨깁니다. `roles`가 없는 스킬은 모든 모드에 보이고 메인 에이전트는 검사를 건너뜁니다. `roles:`의 이전 이름은 정규화됩니다(`general` → `executor`, `researcher` / `librarian` → `explore`). `skill_view`는 대상 SKILL.md를 직접 읽으므로 같은 게이트를 적용하고 delegate의 `load_skills` 검증도 동일한 필터를 씁니다. 내장 태그: `multimodal_rag` / `llm_wiki`는 executor에서 숨겨지고(`explore`에는 보임), `bugfix-contract`는 executor 전용이며, 멀티미디어 체인과 `code_wiki`는 전체 공개를 유지합니다.

## 🔒 spawn 권한 가드

깊이 기반 spawn 권한은 두 개의 독립 지점에서 집행되므로 단일 누출로 권한 상승이 불가능합니다(기능 역할 봉쇄는 세 번째 직교 게이트입니다——아래 주석 참조):

- **조립 시점(주 게이트).** 최종 허용 목록이 역할 허용 목록과 `extra_tools`로 구축된 뒤, Phase 8.6이 이를 `can_spawn_children(role)`과 교집합합니다: spawn할 수 없는 모든 역할에서 `sessions_spawn`과 `sessions_yield`가 목록에서 제거됩니다. 상속 모드에서는 목록이 비어 있고 기본 거부 목록이 이미 이 쌍을 막으므로 교집합은 무연산입니다.
- **호출 시점(심층 방어).** `check_spawn_permission(session_id)`는 먼저 정규 호출자 키를 해석하고(자식·swarm 키는 그대로, 다른 id는 `agent:main:session:` 접두사), 다음으로 깊이를 해석하며(실행 레코드 우선, 세션 키 형태 차선), 마지막으로 깊이 역할을 해석해 spawn할 수 없는 호출자를 거부합니다. `(allowed, reason)` 튜플을 반환하고 결코 예외를 던지지 않으며, 도구는 기존 문자열 계약으로 거부를 렌더링합니다.

```text
조립: 최종 허용 목록 ∩ can_spawn_children(role)   → sessions_spawn / sessions_yield 제거
호출: check_spawn_permission(session_id)          → "status=forbidden", 예외 없음
```

호출 시점 가드는 `sessions_spawn`(권한 상승 경로)을 도구와 런타임 spawn 래퍼 양쪽에서 뒷받침합니다. `sessions_yield`는 조립 시점 제거만으로 보호됩니다.

**기능 모드 봉쇄(세 번째, 직교 게이트).** 깊이는 자식이 spawn을 *할 수 있는지*를 정하고, 봉쇄는 *어떤 모드*를 spawn할 수 있는지 정합니다. `_check_role_containment`(`spawn/core.py`)는 요청자 자신의 run 레코드만 읽고(단일 홉, 조상 체인 순회 없음) `SPAWN_ALLOWED_CHILD_ROLES`(`types/functional_role.py`)를 참조합니다: `executor`는 `executor` / `explore`, `explore`는 `explore`만 spawn 가능하며 항목이 없으면 같은 모드만, `MAIN`(run 레코드 없음)은 무제한입니다. 다단계 안전성은 단일 홉 불변식에 기대며 허용되는 부모 이외의 자식은 읽기 전용이므로 쓰기 모드가 읽기 전용 모드를 거쳐 쓰기 모드에 도달할 수 없습니다. 허용되지 않는 모드는 거부되고(결코 조용히 바꾸지 않음) 오류 문구가 허용 집합과 출구를 알려줍니다: `Pass functional_role="<one of the allowed modes>"; use a main agent to spawn a different mode.`
## 🧩 전략 표와 가드된 상태 전환

두 가지 상태 판단을 명시적 객체로 만들었습니다(2026-11-09 설계 감사):

- **구조화 출력 강등**은 `agent/tools/subagent/model_caps.py`의
  `StructuredOutputStrategy`(`level`, `label`, `sends_json_mode`,
  `thinking_off`, `local_validation_fatal`)입니다. spawn 경로는 저장된 정수를
  `strategy_for()`로 한 번 해석한 뒤 플래그를 읽습니다. 정수는 디스크 호환
  형식으로 남지만, 호출 지점은 더 이상 `level >= 1/2`를 비교하지 않습니다.
  저장 항목은 `escalated_at`과 `reprobe_count`도 보관하며, `get_level`은
  24시간 → 48시간 → 7일 후 한 단계 내립니다. `confirm_level`은 spawn이 그 하위
  레벨에서 성공했을 때 확정하고, 일시적인 429 / 레이트 리밋 / 타임아웃 / 연결
  오류는 강등을 유발하지 않습니다. 시스템 설정 → 모델 설정에서
  `GET|DELETE /sherry-config/model-caps`로 목록을 보고 지울 수 있습니다.
- **완료 전달**은 단일 전환 표
  (`registry/delivery_state.py::_ALLOWED_TRANSITIONS`)를 통과합니다. 모든
  `mark_delivery_*`가 `transition_delivery()`를 호출하므로 `DELIVERED`와
  `DISCARDED`는 종단 상태이며, 잘못된 간선은 `InvalidDeliveryTransitionError`을
  발생시킵니다. 동일 상태 전환은 크래시 복구를 위해 멱등입니다.

## 🧱 spawn 요청, 모듈 분리, 완료 이벤트

2026-11-10 설계 감사는 동작을 바꾸지 않고 spawn을 재구성했습니다:

- `spawn/request.py::SpawnRequest`는 오케스트레이션이 받는 불변 요청입니다.
  `spawn_subagent_direct(request=None, **legacy)`는 `from_legacy`로 기존
  키워드 인자 호출을 유지합니다.
- `spawn/core.py`는 732줄 파사드가 되었고, 각 단계는 `handoff.py`,
  `validation.py`, `isolation.py`, `child_agent_factory.py`, `lifecycle.py`,
  `ptc_prefill.py`로 이동했습니다. 파사드는 기존 import의 모든 이름을
  re-export합니다.
- 자식 완료는 이벤트 기반입니다. 종단 전이가
  `registry/completion_events.py`(기반 `runtime/event_wait.py`)로 publish되고
  `taskflow_wait_all`이 깨어납니다. 기존 poll 간격은 누락 알림용 폴백으로
  남습니다.

## 🧪 완료 판정기와 goal loop

완료 판정기(`spawn/completion_judge.py`)는 서브에이전트 계층 게이트입니다. 온도 `0`의 보조 LLM이 작업, 자식의 최신 응답(`8000`자로 절단. 미설정 시 기존 기준이며 serving model 출력 예산에 따라 조정됩니다), 자식 세션의 검증 증거 요약, 그리고 작업의 수용 기준을 받아 `DONE`, `CONTINUE`, `DRIFTED` 중 하나를 한 문장 이유와 함께 반환합니다. `CONTINUE`는 짧은 연속 프롬프트를, `DRIFTED`는 `drift_correction` 지시를 전달합니다. 파싱은 단계적으로 안전하게 퇴화하며——먼저 JSON 복구, 다음으로 정규식 스캔——모델 오류나 사용할 수 없는 출력은 명시적 페일오픈 이유와 함께 `DONE`으로 확정됩니다.

**작업 고정(앵커링).** 자식 작업은 system prompt가 아닌 첫 작업 `HumanMessage`(`metadata.origin="user"`와 `subagent_task=true` 표시)에 담겨 전달됩니다. system prompt는 작업을 포함하지 않으며 재사용되는 자식 세션의 단계 사이에서 바이트 안정적입니다. spawn 시 완전한 최종 `user_message`도 자식 state register의 `subagent_current_task` 키에 이중 기록되며(`run_id` / `flow_id` / `step_id` 포함, 비-TaskFlow 자식은 flow/step이 빈 문자열), 초기 작업 메시지에도 대응하는 `task_run_id` / `task_flow_id` / `task_step_id` metadata가 붙습니다. 압축 후에는 summary pair 뒤에 현재 run의 스냅샷을 재구성하고(`task_snapshot=true`), 현재 원본 anchor가 preserved tail에 남아 있으면 중복 없이 유지하며 이전 step은 기록으로만 남겨 재주입하지 않습니다. state가 없는 레거시 세션은 마지막 `subagent_task` 태그 메시지로 폴백합니다. spawn 시 작업에서 추출한 규범 조항은 자식 state register의 `subagent_task_acceptance` 키에 이중 기록되어 판정기에 표시되고, 자식 세션 상태가 해제될 때 삭제됩니다.

goal loop는 예산이 한 턴을 초과하는 모든 spawn에서 실행되고, `COMPLETION_JUDGE["goal_max_turns"]`(기본 `5`)를 예산으로 삼아 첫 턴까지 포함합니다. spawn별 `goal_max_turns` 파라미터가 이를 재정의합니다. `CONTINUE`일 때 판정기의 프롬프트는 **같은 checkpoint 스레드**의 다음 `HumanMessage`로 주입되므로, 연속은 새 대화가 아니라 같은 자식 대화를 연장합니다.

```text
턴 1 ─► 판정기 DONE ────────────────────────────────────────► 확정
     ├─► 판정기 CONTINUE(continuation_prompt) ─► 턴 2 ─► 판정기 …
     └─► 판정기 DRIFTED ─► drift_correction(작업＋수용 기준) 주입 ─► 턴 2 ─► 판정기 …
            (DONE, 빈 연속 프롬프트, 또는 turns_used == goal_max_turns까지 반복)
```

`DRIFTED`는 최근 작업이 원래 작업에 기여하지 않을 때를 뜻합니다(파일 읽기 같은 준비 작업은 `CONTINUE`/`DONE`으로 유지). 드리프트가 감지되면 `metadata={"internal": true, "provenance": "drift_correction"}`가 붙은 교정 `HumanMessage`가 주입되어 작업과 수용 기준(또는 판정기 자체의 교정 텍스트)을 인용합니다. 드리프트 카운터는 사이의 `CONTINUE`를 거쳐도 초기화되지 않고 누적됩니다. 드리프트가 3회 누적되면 `error="task_drift_3_times"`와 함께 `BUDGET_EXHAUSTED`로 보고됩니다——턴 예산 게이트보다 먼저 판정되므로 마지막 턴의 드리프트가 단순 소진으로 오인되지 않습니다. `goal_max_turns`를 소진하고도 `DONE` 판정이 없으면 실행은 `BUDGET_EXHAUSTED`로 확정되고 `error="goal_loop_budget_exhausted"`가 기록됩니다——자식은 작업했지만 완료를 증명하지 못한 상태입니다. 연속 프롬프트가 비어 있어도 루프는 끝납니다. 예산 `1`이면 자식은 단일 턴으로 남고, 판정기는 아예 호출되지 않습니다. 기존 run 수준 상한은 제거되었습니다. 연속 턴(goal-loop의 `CONTINUE`/`DRIFTED`와 steer)은 `CONTINUATION_TURN`을 설정해 `before_agent`가 `iteration_budget_used`와 부스트된 `iteration_budget`을 초기화하지 않고 유지합니다. 연속 시작 시 남은 예산이 원래 상한의 50% 이하이면 `try_continuation_boost`가 3회 감소 부스트(base, ceil(2/3 base), ceil(1/3 base), 1.5x 상한: explore 120->180, executor 150->225)를 더합니다. 연속된 긴 결과의 유사도가 >80%이면 부스트를 거부합니다. 부스트 불가 상태에서 `used >= cap`이면 루프는 `BUDGET_EXHAUSTED`와 `error="goal_loop_budget_exhausted_no_boost"`로 종결됩니다.

## 🤝 하위 에이전트 핸드오프(Phase 1)

각 하위 에이전트는 **하나의 JSON 객체** 봉투를 반환합니다.
provider가 강제하는 엔벨로프는 `status`, `summary`, `details`, `errors`, `next_steps`와
**자기 계층**의 경험 필드 5개를 담은 `handoff` 하위 객체 — `task_understanding`,
`discovered_hard_constraints`, `locked_decisions`({decision, reason}),
`failed_branches`({branch, failure_reason}), `success_steps`
({step, tool, params, outcome}) — 를 포함합니다. `inject_handoff_and_result_into_schema`가
단계의 업무 `output_schema`에 엔벨로프를 병합하고,
`StructuredOutputInjectMiddleware`가 자식의 매 모델 호출에서 이를 유지합니다.
레벨 0은 에이전트 생성 시 병합 schema를 선언하고(LangChain 1.3 ToolStrategy는
구조화 도구의 사전 선언이 필요) provider가 강제하므로 handoff가 사라지지 않습니다.
레벨 1/2는 JSON mode＋프롬프트 유도를 유지하고 실행 후 병합 schema로 검증합니다.
schema가 있는 단계의 저장 결과는 원래 업무 필드만 남기도록 축소되어(엔벨로프와
`handoff` 제거) TaskFlow resume이 원래 schema로 검증할 수 있습니다.

완료 시 `_extract_handoff_json`이 JSON의 `handoff` 하위 객체를 읽고(기존의 마지막
fenced ```json 블록도 하위 호환), 다섯 필드를 `run.completion.handoff`에 저장합니다.
메타데이터(`depth`/`agent_label`/`outcome`/`children`)는 모델이 채우지 않으며
코드가 주입합니다. run 레코드는 spawn 시점의 TaskFlow 좌표(`step_id`/`flow_id`)도
가지며, 부모 전달은 전체 결과 대신 JSON의 `summary`/`status`/`details`를 렌더링합니다.

plan 추출은 모든 하위 run의 핸드오프를 읽고 **현재** plan 스냅숏으로
필터링합니다(cancelled todo / superseded flow의 run은 제외하고,
`resolved_position`은 `step_id`를 todo의 **현재** 위치로 다시 매핑하며
`step_id - 1`은 쓰지 않습니다). 계층별 트리로 조립하고(부모가 필터된 고아
노드는 루트로 승격), 깊이 우선으로 `failed_branches` / `success_steps` / `hard_constraints` /
`locked_decisions`에 평탄화하며 각 항목에 `source` 라벨
(`depth-1:label > depth-2:label`)을 붙입니다. 원본 병합 트리는 추출 LLM **전에**
`handoff-tree.json`에 기록되므로(원자적·멱등 덮어쓰기) 중단되어도 잃지 않습니다.
LLM의 `plan-summary.json`은 그 위의 두 번째(손실) 계층입니다.
`knowledge(action="read", layer="handoff")`가 원본 트리를 반환하고, 시스템
프롬프트의 지식 블록에는 한 줄 카운트(실패 브랜치 / 성공 단계 / 하드 제약)가 추가됩니다.

하위 에이전트의 요약기는 핸드오프를 압축 너머로 유지합니다: `SummaryDoc`에
`failed_branches`(`failed_branches_max_items` 상한)와 `success_steps`
(`success_steps_max_items` 상한; 탐색 중 임시 항목은 방향이 정해지면 최종
curated 직행 경로로 교체)를 추가하고, `constraints` 규칙은 HARD 제약을 먼저
쓰도록 지시하며, 각 하위 요약은 **깊이 연동** 예산을 씁니다 —
`summary_total_max_tokens_base`(5000)에 가장 깊은 층보다 위의 각 층마다
`summary_total_max_tokens_depth_step`(1000)을 더하며, 메인 에이전트는 기존
4000을 유지합니다.

## 🚦 계층화된 완료 게이트

완료 게이트는 기본 활성화이며 `COMPLETION_JUDGE["enabled"]`와 `EVIDENCE_RECONCILIATION["enabled"]`로 판정기와 목표 게이트를 끌 수 있습니다.

네 게이트가 자식 실행에서 바깥으로 쌓입니다. 넷 모두 상시 켜져 있고, 입력은 예산과 판정 기준뿐입니다.

| # | 계층 | 게이트 | 필요한 입력 | 페일오픈 동작 |
|---|------|--------|-------------|----------------|
| 1 | 자식 실행 | 완료 판정기 + goal loop(`spawn/completion_judge.py`) | 작업, 최신 응답, 증거 요약; 예산 `goal_max_turns`(기본 `5`) | 모델 오류 / 파싱 불가 → `done` |
| 2 | 단계 | CompletionJudge 통합 완료 게이트(`spawn/completion_judge.py`) + 결정적 handoff 사실 확인(`evidence_collector.py::verify_step_evidence`) | 단계의 `judge_criteria` / `validation_criteria`(기준이 있는 단계는 `run.completion.judge_verdict` / `judge_feedback` 읽음) | 판정 누락 / `continue` / `drifted` → `COMPLETION_JUDGE["on_judge_error"]`(기본 `block`); 모델이 `failed`를 반환해도 방어적으로 `done`으로 폴백 |
| 3 | 흐름 | `taskflow(action="finish")` 게이트 dag_completeness / unresolved_steps / evidence_reconciliation(`agent/tools/taskflow/tools/taskflow_finish.py`) | DAG 상태와 흐름 증거 | 원장 읽기 불가 → 통과 |
| 4 | 부모 턴 | 완료 drain 프로그램 게이트(`agent/middlewares/subagent_completion_drain/`) | 세션의 검증 증거 요약 | 조회 실패 → 게이트 생략 |

**2계층——CompletionJudge.** 독립적인 단계 단위 LLM 판정기는 더 이상 없습니다. CompletionJudge는 모든 서브에이전트의 통합 완료 게이트입니다: 먼저 결정적 handoff 사실 확인과 네 가지 검사(`evidence_collector.py::verify_step_evidence`: 선언 파일 vs shadow git dirty_paths, 데이터 출처 선언 vs trajectory 도구 호출, `expected_evidence_chain` 커버리지, `allowed_paths` 수정 경계 및 예상 외 영향)를 수행한 뒤, 선택적 보조 LLM 의미 판정(`done` / `continue`; 프롬프트는 `failed`를 금지하며 모델이 반환해도 방어적으로 `done`으로 강제)을 냅니다. 하드 팩트 모순은 **LLM을 호출하지 않고** `FAILED`와 피드백을 직접 반환합니다. `taskflow(action="resume")`이 자식 결과를 주입한 뒤, 기준이 있는 단계는 `run.completion.judge_verdict` / `judge_feedback`를 읽습니다: `done`은 통과, `failed`는 피드백과 함께 재디스패치하여 재시도 횟수가 `COMPLETION_JUDGE["max_retries"]`(기본 `2`)에 도달하면 차단, 누락 / `continue` / `drifted`는 `COMPLETION_JUDGE["on_judge_error"]`(기본 `block`)를 따릅니다. CompletionJudge는 증거 원장을**소비하지 않습니다**——그 대조는 Gate C의 몫입니다.

**3계층——흐름 게이트.** `taskflow(action="finish")`는 다음을 모두 만족할 때까지 `DONE` 전환을 거부합니다: dag_completeness가 모든 단계를 `done` 또는 `blocked`로 보고, unresolved_steps가 차단된 단계를 보지 않고, evidence_reconciliation이 `FAIL`이나 `[stale]` 흐름 증거를 보지 않습니다(그리고 `description`이 있는 흐름의 단계 수가 `EVIDENCE_RECONCILIATION["min_steps"]` 이상일 때만 도는 옵트인 읽기 전용 라이트 포크 evidence_reconciliation Phase 2 확인).

**4계층——부모 턴 게이트.** drain이 대기 중인 완료 캐리어를 주입할 때 부모 세션의 증거도 검사합니다. 캐리어는 그대로 주입되고, 세션에 통과 증거가 없으면 필수 검증 메시지가 그 뒤에 덧붙습니다. 이 검사는 무조건적이며——어떤 설정으로도 끌 수 없고——증거 조회 자체가 이용 불가능할 때만 페일오픈합니다.읽는 표시는 flow 게이트와 같습니다: `[stale]` 또는 `[broken]` 행은 통과가 아니므로, 이후 쓰기로 무효화된 자식의 작업을 검증된 것처럼 drain할 수 없습니다.

**완료 병합과 크래시 복구.** 같은 TaskFlow에 아직 `DISPATCHED` 상태인 다른 스텝이 있으면 `delivery.py`는 EventBus dual-path와 auto-turn을 건너뛰고 완료를 steering queue에 넣습니다. 플로우의 마지막 완료만 메인 에이전트를 한 번 깨우며, 4계층 drain이 대기 중인 캐리어를 한 번의 모델 호출에 모두 주입합니다. 스위퍼는 자식 실행이 TERMINAL이 된 뒤 `TASKFLOW_INFRA["dispatched_orphan_grace_s"]`(300초)를 넘긴 `DISPATCHED` 스텝을 `child_dead_after_grace`로 실패 처리하고, `pending_injections`는 소비된 묘비를 500개로 제한해 중복이 drain된 run을 되살리지 못하게 합니다. 레코드는 `flow_id`를 가지며 계획/TaskFlow 삭제·정리(및 세션 정리) 시 일치하는 행을 묘비까지 삭제합니다.

**재시작 의미론.** 재시작을 넘겨 살아남는 태스크는 없으므로 디스크에서 복원된 RUNNING run은 `pause_reason=process_restart`가 붙은 TIMEOUT으로 종료 상태가 됩니다(RUNNING으로 두면 모든 생존 판정이 자식이 살아 있다고 믿습니다). 또한 영속된 단조 타임스탬프는 복원 지점으로 재기준화됩니다——이전 프로세스의 값이 몇 시간 전이나 미래로 읽혀 각 만료 판정을 조용히 무효화했기 때문입니다. 전달은 PENDING으로 남고 sweeper의 미전달 스캔이 공지하므로, 소유한 step은 DISPATCHED에 머무르지 않고 결과를 알게 됩니다. INTERRUPTED run을 kill할 때도 여기서 세션 단위 가드 상태를 해제합니다: `finally`에서 그것을 할 살아 있는 자식 에이전트가 더는 없습니다.

파싱된 부정적 판정은 항상 차단합니다: 페일오픈이 덮는 것은 모델 오류, 파싱 불가능한 출력, 이용 불가능한 조회이며 실제 `failed` 판정이나 실패한 증거 행이 아닙니다. 게이트 내부 세부(브레이커 임계값, announce 재시도, 증거 원장)는 [런어웨이 루프 방지 README](../loop-prevention/README.ko.md)와 [장기 실행 작업 README](../long-running-tasks/README.ko.md)에 있습니다.

## 🔗 다른 하위 시스템과의 관계

| 하위 시스템 | 이 경계를 넘는 것 | 세부 |
|-------------|-------------------|------|
| TaskFlow 엔진 | 단계 디스패치, `judge_criteria`, `expected_evidence_chain`, `allowed_paths`, `aggregate_deps`, 흐름 게이트 dag_completeness / unresolved_steps / evidence_reconciliation(+ 읽기 전용 라이트 포크 evidence_reconciliation Phase 2) | [장기 실행 작업](../long-running-tasks/README.ko.md) |
| 런어웨이 루프 방지 | 완료 게이트, 판정기 예산, drain과 announce 재시도 동작 | [런어웨이 루프 방지](../loop-prevention/README.ko.md) |
| 컨텍스트 엔진 | 자식 트랜스크립트는 `MessagePersistenceMiddleware`를 통해 MesMemory에 영속화된다(자식 세션 삭제 시 세션 범위 행이 제거된다). 완료 캐리어도 함께 저장된다 | [Context Engine README](../../context_engine/README.ko.md) |
| 런타임 레인 | `SUBAGENT` 레인이 동시 자식 실행을 제한; 초과 spawn은 `PENDING`으로 대기 | [런어웨이 루프 방지](../loop-prevention/README.ko.md) |
| 메모리 저장소 | 비어 있지 않은 drain은 공유 SQLite 메모리 저장소를 다시 로드(`load_from_store()`, 페일오픈)합니다. 쓰기 되돌림은 없습니다 | [서브에이전트 시스템 README](../../agent/tools/subagent/README.ko.md) |

### 🧵 합성 집계

`taskflow(action="run_task", aggregate_deps=True)`는 합성 단계를 표시해 디스패치되는 작업 텍스트에 의존 단계의 기록된 결과를 싣습니다. 플래그는 단계에 저장되고, `build_task_with_dep_results(step, steps, results)`가 `depends_on` 순서로 `## Upstream Results` 블록을 덧붙입니다. 각 의존성마다 `### {step_id}` 절 하나를 두고, 의존성의 `child_session_key`를 흐름의 `{child_session_key, result, result_hash}` 레코드와 대조합니다. 기록이 없는 의존성은 `no result recorded` 자리표시자를 기여합니다. 집계는 디스패치나 재시도마다 안정적인 레코드에서 다시 도출되므로 저장된 단계 작업이 재작성되는 일은 결코 없습니다. 플래그가 없으면 작업 텍스트는 그대로입니다. 전체 동작은 [장기 실행 작업 README](../long-running-tasks/README.ko.md)에 있습니다.

## ⚙️ 설정

| 노브 | 위치 | 기본값 | 효과 |
|------|------|--------|------|
| `goal_max_turns` | `config/features/agent_side/completion_judge.py` | `5` | goal loop 턴 안전망(첫 턴 포함; 연속 부스트가 주요 예산 제한) |
| spawn별 `goal_max_turns` | `sessions_spawn` 파라미터 | `None` → 설정값 | 단일 spawn의 예산 재정의 |
| spawn별 `run_timeout_seconds` | `sessions_spawn` 파라미터 / `SubagentConfig.run_timeout_seconds` | `600`초 | 실행 **및 그 하위 트리**의 벽시계 상한: 실행에 고정되고, 자손은 부모의 남은 예산으로 상한이 적용됨(1초 즉시 실패 하한); OK가 아닌 부모는 살아 있는 자손을 캐스케이드 kill |
| `max_retries` | `config/features/agent_side/completion_judge.py` | `2` | TaskFlow resume가 단계를 차단하기 전 `FAILED` 판정을 재시도하는 횟수 |
| `default_functional_role` | `SubagentConfig` | `"executor"` | 힌트와 `agent_id` 일치가 모두 실패할 때의 폴백 모드 |
| `roles_override_dir_name` | `SubagentConfig` | `"subagent_roles"` | 선택적 역할 재정의를 두는 워크스페이스 디렉터리 |
| `max_spawn_depth` | `SubagentConfig` | `2` | 역할이 `LEAF`로 뒤집히는 깊이(하드 상한 `2`) |
| `verify_commands` | `config/features/agent_side/evidence_ledger.py` | test / lint / build / typecheck / format 명령군 | 검증 증거로 자동 기록되는 명령 |
| `result_text_caps` | `agent/tools/subagent/output_caps.py` | 기존 값 | 설정된 serving model 출력 예산 `W`에 따라 저장/전달/요약/판정/읽기 상한을 `W/8000`으로 조정합니다. 미설정 시 기존 값 유지 |
| `role_profile_max_output` | `AGENT_CONFIG.subagent_models[role].max_output_tokens` | `8192` | 역할 모델 프로필 자체의 출력 상한(10진 문자열, 최소 8K)입니다. 자식 요청과 결과 텍스트 상한 모두에 사용되며 MAIN 환경 예산과 무관합니다 |
| `executor_max_iterations` | `config/features/agent_side/iteration_budget.py` | `150` | executor 자식의 턴당 모델 호출 예산(도구 결과는 무료)입니다. 다른 서브에이전트 역할은 `explore_max_iterations=120`을 유지합니다. `iteration_budget_sub`는 기본값 150이며 실효 상한을 제한합니다 |

## 🗺️ 테스트 맵

| 영역 | 테스트 |
|------|--------|
| 역할 enum과 로더 | `tests/agent/tools/subagent/types/test_functional_role.py`, `tests/agent/tools/subagent/roles/test_loader.py` |
| 역할 기반 spawn 동작 | `tests/agent/tools/subagent/spawn/test_functional_role_integration.py`, `tests/agent/tools/subagent/spawn/test_system_prompt_role.py` |
| spawn 권한 가드 | `tests/agent/tools/subagent/test_spawn_privilege_guard.py` |
| 기능 역할 봉쇄 | `tests/agent/tools/subagent/test_spawn_role_containment.py` |
| 완료 판정기와 drain | `tests/agent/tools/subagent/test_completion_judge.py`, `tests/agent/tools/subagent/test_completion_drain.py` |
| 부모 턴 게이트 | `tests/agent/middlewares/test_completion_drain_gate.py` |
| 완료 판정기 / 단계 증거 | `tests/agent/tools/subagent/test_completion_judge.py`, `tests/agent/tools/taskflow/test_evidence_collector.py`, `tests/agent/tools/taskflow/test_resume_with_judge.py` |
| 흐름 게이트 | `tests/agent/tools/taskflow/test_finish_gate.py` |
| 합성 집계 | `tests/agent/tools/taskflow/test_synthesize.py`, `tests/agent/tools/taskflow/test_synthesize_e2e.py` |

## ⚠️ 한계

- CompletionJudge는 판정기 내부에서 설계상 페일오픈입니다: 도달할 수 없거나 파싱할 수 없는 모델은 `done`으로 확정됩니다. TaskFlow 단계 게이트에서는 판정 누락 / `continue` / `drifted`가 `COMPLETION_JUDGE["on_judge_error"]`(기본 `block`)를 따르고, 결정적 하드 모순만이 `failed`를 만듭니다. 모델 호출의 가용성이 엄격함보다 우선합니다——멈춘 판정기가 실행을 가두어서는 안 됩니다.
- `goal_max_turns`가 `1`이면 자식은 단일 턴이 되고, 그 spawn에서는 완료 판정기가 호출되지 않습니다.
- 호출 시점 권한 가드가 뒷받침하는 것은 `sessions_spawn`입니다; `sessions_yield`는 조립 시점 제거에만 의존합니다.
- 부모 턴 게이트는 구조화 원장이 아니라 텍스트 증거 요약과 그 `FAIL` / `[stale]` 마커로 추론합니다.
- `aggregate_deps`는 원시 의존성 결과를 연결할 뿐 요약하지 않으므로, 거대한 결과는 디스패치되는 작업 텍스트를 키웁니다.
- 자식 컨텍스트 격리는 설계상 고정입니다: 부모 트랜스크립트를 상속하는 모드는 존재하지 않습니다.
- 자식 checkpoint는 실행 후 최신만 유지됩니다: child thread는 최신 최상위 checkpoint와 그 writes만 남기고 `tools:*` / `model:*` 네임스페이스는 정리됩니다. 메인 세션을 삭제하면 모든 하위 run에 연쇄되며, 부팅 sweep은 루트 세션이 사라진 고아 하위 트리를 삭제합니다.
