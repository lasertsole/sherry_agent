# 5차원 테스트 커버리지

라인 커버리지는 "이 줄이 실행되었는가"만 알려줍니다. 5차원 래치는 그 위에 의미적 커버리지를 추가합니다. 어설션 게이트는 모든 PR에서 실행되고, 나머지 네 개는 야간에 실행됩니다.

| 차원 | 게이트 | 베이스라인 | 워크플로 |
|---|---|---|---|
| 어설션 | `scripts/checks/check_assertion_coverage.py` | `assertion_coverage_baseline.json` | `ci.yml` |
| 변이 (실험적, 게이트 아님) | `scripts/checks/check_mutation_coverage.py` | `mutation_coverage_baseline.json` (초기화 안 됨) | `mutation-coverage.yml` |
| 시나리오 | `scripts/checks/check_scenario_coverage.py` | `scenario_coverage_baseline.json` | `scenario-coverage.yml` |
| 경계값 | `scripts/checks/check_boundary_coverage.py` | `boundary_coverage_baseline.json` | `boundary-coverage.yml` |
| 조합 | `scripts/checks/check_combination_coverage.py` | `combination_coverage_baseline.json` | `combination-coverage.yml` |

## 래치 규칙

`scripts/checks/ratchet_common.py`는 샤드 로딩, 병합, 비교를 공통으로 담당합니다. 모든 게이트는 같은 계약을 따릅니다.

- 이미 커버된 셀은 사라지거나 베이스라인 아래로 내려가면 안 됩니다.
- `category`, `layer`, `expected`, `kind` 같은 메타데이터는 달라지면 안 됩니다.
- 레지스트리에 없는 셀은 조용히 세지 않고 실패로 처리합니다.
- `--update`는 베이스라인을 다시 씁니다. 커버리지를 의도적으로 추가한 리뷰 커밋에서만 사용합니다.

경계값 게이트는 일곱 가지 예외 범주를 필수로 요구합니다: `null`, `oversize`, `concurrency`, `timeout`, `third_party`, `corruption`, `injection`. 조합 게이트는 28가지 설정 쌍과 테넌트, 데이터 버전, DB 상태 셀을 요구합니다. 시나리오 게이트는 레지스트리를 유일한 진실 원천으로 사용하며, 패키지 E2E와 실제 LLM 러너는 명시적으로 요청할 때만 필수입니다.

## 레코더와 마커

백엔드 pytest는 `tests/conftest.py`와 `tests/support/marker_coverage.py`를 통해 마커 셀을 기록합니다: `scenario`, `boundary`, `combination`, `property` (hypothesis 불변 조건은 경계값 샤드에 기록됩니다). 프런트엔드 Vitest는 `client/app/composables/__tests__/scenario-setup.ts`로 자체 시나리오 샤드를 씁니다.

## 명령

```bash
uv run --no-sync python scripts/checks/check_assertion_coverage.py
uv run --no-sync pytest -q -m scenario tests/agent/middlewares/humanInTheLoop/test_user_flows.py tests/skills/builtin/core/test_edge_cases.py
cd client && pnpm run test:scenario
uv run --no-sync python scripts/checks/check_scenario_coverage.py
uv run --no-sync pytest -q -m "boundary or property"
uv run --no-sync python scripts/checks/check_boundary_coverage.py
uv run --no-sync pytest -q -m combination
uv run --no-sync python scripts/checks/check_combination_coverage.py
```

## 변이 진단 (실험적, 게이트 아님)

`mutmut` 3.10은 변이된 소스만 샌드박스에 복사합니다. 이 저장소의 taskflow 모듈은 복사되지 않은 형제 패키지를 가져오므로, 실행이 변이체와 무관한 이유로 실패할 수 있습니다. 따라서 `mutation-coverage.yml`은 최선의 진단일 뿐이며 알림만 출력하고 래칫을 강제하지 않습니다. 또한 `check_mutation_coverage.py`는 모두 0인 기준선을 거부하므로 변이 0개가 하한으로 고정될 수 없습니다. 호환 러너를 사용할 수 있을 때까지 `ci.yml`의 어설션 게이트가 1차원 강제 검사로 유지됩니다.
