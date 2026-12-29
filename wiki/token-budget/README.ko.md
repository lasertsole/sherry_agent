# Session Token 예산

> 세션별 token 상한, 턴 간 사용량 누적, 추정 비용.

## 🎯 개요

세션은 선택적 token **상한**(`StateKey.TOKEN_BUDGET_CAP`)을 가질 수 있습니다.
`TOKEN_BUDGET_USED >= cap`이면 `TokenBudget`
(`agent/middlewares/token_budget/core.py`)이 다음 model call을 종단
`AIMessage`로 단락시키고 provider에 도달하지 않습니다. 턴은 요약 요청으로
끝나며, 운영자는 상한을 올리거나 카운터를 초기화할 수 있습니다.

미들웨어는 `IterationBudget` 옆에 있으며 항상 켜져 있고(비활성화 불가),
상한이 없으면 완전한 pass-through입니다. token 수는 provider의
`usage_metadata`에서 오므로 정확하고, 비용은 추정값입니다. 다만 세션이
USD 상한(`StateKey.TOKEN_BUDGET_USD_CAP`)을 **선택적으로 활성화**하면
추정값도 하드 상한으로 작동합니다. token 상한과 USD 상한 중 먼저 도달하는
쪽이 호출을 차단합니다. 아래 [USD 하드 상한](#-usd-하드-상한) 참조.

## ⚙️ 설정

- `PUT /sessions/budget`으로 상한 설정(`null` 해제, `0` 무제한). 턴 실행 중
  변경은 `TOKEN_BUDGET_CAP_PENDING`에 PARK되고 턴 경계에서 promote됩니다
  (thinking/model 제어와 동일).
- `GET /sessions/budget`은 `{cap, session_cap, default_cap, inherited, used, cost, limited, pending, usd_enabled, usd_cap, session_usd_cap, usd_limited, usd_pending, usd_warn_threshold, ...턴 필드}`을
  반환합니다. `cap`은 다음 턴에 실제로 적용되는 상한(상속된 기본값 포함),
  `session_cap`은 세션 자체의 선택(`null` = 설정한 적 없음, `0` = 명시적 무제한),
  `inherited`는 `default_cap`을 상속 중인지 여부입니다.
- 상한을 설정한 적 없는 세션은 `sherry.jsonc`의 `TOKEN_BUDGET_DEFAULT_CAP`을
  상속합니다(0 = 무제한, 출하 기본값). 세션 자체 값이 항상 우선하므로 세션을 `0`으로
  지우면 명시적 무제한이 되어 양수 기본값으로 되살아나지 않고, `null`은 상속으로
  되돌립니다. 이 값은 모델 호출 경로에 있으므로 프로세스당 한 번만 읽습니다
  (파일은 재시작 후 적용).
- `POST /sessions/budget/reset`은 `TOKEN_BUDGET_USED` /
  `TOKEN_BUDGET_COST` / `TOKEN_BUDGET_LIMITED` / `TOKEN_BUDGET_USD_LIMITED`를
  지우고 상한은 유지.
- `TOKEN_BUDGET_USED` / `TOKEN_BUDGET_COST`는 턴을 넘어 누적되고 mem + DB
  레지스터에 이중 기록됩니다. 턴별 iteration budget으로는 초기화되지 않습니다.
  `clear_session`은 다른 session state와 함께 삭제합니다.
- `budget_warning`은 `MODEL_PRICING["budget_warn_threshold"]`(0.80)에서 1회,
  `budget_limited`는 상한 최초 도달 시 1회 WS로 best-effort 전송됩니다.

- **Token 예산**은 세션 단위 오른쪽 패널 탭(`TokenBudgetPanel.vue`, 오른쪽 패널 → 「현재 세션」)으로 해당 대화의 상한을 편집하고 사용량을 초기화합니다. 입구는 컨텍스트 지표 팝오버 하단이며, 상한이 앱 설정을 상속하는지 이 세션 전용인지 보여 주고 상한 입력란을 비워 저장하면 무제한이 됩니다. 탭 페이로드에 세션이 없을 때만 빈 상태를 표시합니다.
## 🧮 가격 조회

가격표는 `.models`에서 사용자가 설정합니다:

```jsonc
"MODEL_PRICING_TABLE": "{\"glm-5\": {\"input\": 0.5, \"output\": 1.5}, \"_default\": {\"input\": 0.5, \"output\": 1.5}}"
```

값은 JSON OBJECT를 JSON 문자열로 직렬화한 것이며, 평면 `.models` key/value
편집기에서도 동작합니다. 기존 파일에 표가 없으면 import 시 추가됩니다
(템플릿이 기본 항목 제공).

`TokenBudget._cost_delta`는 네 단계로 비용을 해석합니다:

1. `usage_metadata` / `response_metadata`의 provider 직접 반환 cost
   (`cost` / `total_cost` / `estimated_cost`, 또는 `prompt_cost` +
   `completion_cost`)를 그대로 사용;
2. 없으면 `config/features/infra_side/model_pricing.py::resolve_model_pricing`이
   사용자 표(정확한 이름, 다음 `/` 뒤의 이름)를 조회;
3. 다음으로 로컬 litellm 캐시 `src/data/litellm_prices.json`(gitignored;
   `uv run --no-sync python scripts/sync_litellm_prices.py`로 갱신);
4. 마지막으로 표의 `_default`(표 자체를 쓸 수 없으면 `input $0.5/M` /
   `output $1.5/M`).

기본적으로 상한은 token만 기준으로 하며 추정값은 표시용일 뿐 차단에는 쓰이지
않습니다. USD 상한을 활성화한 세션은 다릅니다(아래 참조).

## 💵 USD 하드 상한

USD 차원은 **기본적으로 꺼져** 있으며 두 단계의 활성화가 필요합니다:
`sherry.jsonc`의 앱 수준 마스터 스위치 `TOKEN_BUDGET_USD_ENABLED`
(메뉴 → 시스템 설정 → 앱 구성, 이후 백엔드 재시작)와 세션 단위 상한입니다.
스위치가 꺼진 동안은 세션이 무엇을 저장했든 USD 차단이 작동하지 않아
기본 설치는 token 전용 동작을 유지합니다. `GET /sessions/budget`은
`usd_enabled: false`와 꺼진 `usd_cap`을 보고하며, 저장값은
`session_usd_cap`에 남아 스위치를 다시 켤 때 복원됩니다.

`StateKey.TOKEN_BUDGET_USD_CAP`은 누적 추정 비용(`TOKEN_BUDGET_COST`)에 대한
선택적 **세션 단위** 상한입니다. 스위치가 켜진 경우 `null`/`0`은 USD 차단 없음,
`>0`은 그 달러액으로 상한을 둡니다.
`TOKEN_BUDGET_COST >= usd_cap`이 되면 `TokenBudget`은
`[SYSTEM] USD budget exhausted` 메시지로 다음 모델 호출을 차단하고
`TOKEN_BUDGET_USD_LIMITED`를 래치합니다(초기화, 상한 변경, promote 시 해제).
동일한 `budget_warn_threshold`(0.80)가 USD 차원에도 한 번 `budget_warning`
WS 프레임을 보내며, warning 래치는 차원별로 독립입니다. token 상한과 USD
상한은 서로 독립이며 먼저 도달하는 쪽이 적용됩니다. `ChildTokenBudget`은
자식의 비용을 루트 부모 세션에 합산하므로 중첩된 서브에이전트도 부모의 USD
상한 대상입니다.

`PUT /sessions/budget`은 `cap` / `turn_cap`과 함께 `usd_cap`
(`float | null | 0`)을 받습니다. 턴 중 변경은 `TOKEN_BUDGET_USD_CAP_PENDING`에
PARK되고 턴 경계에서 promote됩니다. `GET`은 `usd_cap`, `session_usd_cap`,
`usd_limited`, `usd_pending`, `usd_warn_threshold`를 반환합니다. Token 예산
패널은 USD 상한을 전용 진행 바와 래치 태그가 있는 두 번째 축으로 편집합니다.

## 🧮 턴당 예산(메인 + 서브에이전트)

`TOKEN_BUDGET_TURN_CAP`은 현재 턴의 선택적 상한입니다. `TokenBudget`은
`before_agent`에서 turn id를 만들고 `TOKEN_BUDGET_TURN_USED`,
`TOKEN_BUDGET_TURN_MAIN_USED`, `TOKEN_BUDGET_TURN_CHILD_USED`,
`TOKEN_BUDGET_TURN_COST`, `TOKEN_BUDGET_TURN_LIMITED`를 초기화합니다. 각 자식은
spawn 시 `TOKEN_BUDGET_PARENT = {session_id, turn_id}`를 받고, 손자 이하 깊이는
부모의 기존 귀속을 그대로 상속합니다(직접 부모를 새 루트로 삼지 않습니다).
`ChildTokenBudget`이 그 사용량을 루트 부모의 SESSION 카운터에(항상), 같은 턴이면
turn 카운터에도 더합니다. 따라서 turn 합계는 메인 + 모든 깊이의 자손이며,
session의 `used/cost`에도 모든 자손이 포함됩니다.

`GET /sessions/budget`은 `turn_cap`, `session_turn_cap`, `default_turn_cap`,
`inherited_turn`, `turn_used`, `turn_main_used`, `turn_child_used`,
`turn_cost`, `turn_limited`, `turn_pending`도 반환합니다. 설정하지 않으면
`sherry.jsonc`의 `TOKEN_BUDGET_DEFAULT_TURN_CAP`을 상속하며,
`PUT /sessions/budget`은 `cap`과 `turn_cap`을 함께 받습니다(각 `null`은 해제,
`0`은 명시적 무제한). 초기화는 두 카운터를 모두 지우고 두 상한은 유지합니다.

## 🌐 HTTP API

| Method | Path | Body / query |
| :--- | :--- | :--- |
| `GET` | `/sessions/budget` | `?session_id=<sid>` |
| `PUT` | `/sessions/budget` | `{session_id, cap?: int \| null, usd_cap?: float \| null, turn_cap?: int \| null}` |
| `POST` | `/sessions/budget/reset` | `{session_id}` |

## 🧪 테스트

`tests/agent/middlewares/test_token_budget.py`(단락, 누적, provider cost,
warning/limited 이벤트), `tests/server/test_token_budget_settings.py`
(idle 쓰기, busy park/promote, reset, latch 해제),
`tests/config/test_model_pricing.py`(표 로드, litellm/default 우선순위,
provider 접두 이름),
`tests/server/trigger/http/test_token_budget_api.py`(HTTP 상한 설정 → 미들웨어
누적 → 단락 → GET 보고 → reset의 엔드투엔드 경로).
