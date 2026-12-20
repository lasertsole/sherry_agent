# 유한 상태 기계 매트릭스 커버리지

이 저장소는 줄 커버리지 외에 의미적인 유한 상태 기계 커버리지도 측정합니다. 매트릭스 테스트는 실제 가드, 저장소 CAS, 이벤트 핸들러, 프런트엔드 컴포저블 액션을 구동하고 통과한 경로를 기록합니다.

## 커버리지 차원

| 차원 | 의미 | 전체 목표 |
|---|---|---|
| 상태 | 모든 상태를 한 번 이상 관찰 | `S` |
| 전이 | 모든 `(from, to)` 간선을 한 번 이상 구동 | `S x S` |
| 전이 쌍 | 모든 `(s0, s1, s2)` 연속 경로를 구동 | `S x S x S` |
| 이벤트 | 모든 `(state, event, next_state)` 경로를 구동 | `S x E x S` |

거부되는 간선도 실제 거부, no-op, 다운그레이드 동작을 검증하면 커버리지에 포함합니다. 결과 열거형, 표시용 미러 필드, `BgStatus.UNKNOWN` 같은 의사 상태는 전체 매트릭스 대신 상태 스모크만 대상으로 합니다.

## 테스트 헬퍼

- 백엔드：`tests/support/fsm_matrix.py` 의 `MatrixRecorder`。
- 프런트엔드：`client/app/composables/__tests__/helpers/fsm-coverage.ts`。
- 각 테스트 프로세스는 `temp/fsm-coverage/` 에 고유한 JSON 샤드를 기록합니다. split runner 와 Vitest 는 충돌하지 않는 샤드 이름을 사용합니다.

## 래칫 게이트

`scripts/checks/check_fsm_coverage.py` 는 샤드를 병합하고 `scripts/checks/fsm_coverage_baseline.json` 과 비교합니다.

- baseline 에 없는 새 FSM key 는 실패합니다.
- 어떤 차원이든 covered 수가 감소하면 실패합니다.
- covered 수가 증가하면 통과합니다.
- `--update` 는 baseline 을 명시적으로 갱신합니다. 검토된 증가 커밋에서만 사용해야 합니다.

## 명령

```bash
uv run --no-sync pytest -q -m fsm tests/agent/tools tests/checks/test_check_fsm_coverage.py
uv run --no-sync pytest -q -m fsm tests/test_fsm_secondary_matrix.py
uv run --no-sync pytest -q -m fsm tests/server/queue/test_user_input_queue_matrix.py
cd client && pnpm run test:fsm
uv run --no-sync python scripts/checks/check_fsm_coverage.py
```

전용 GitHub Actions workflow `.github/workflows/fsm-coverage.yml` 이 `main` 및 `dev` 로의 push / pull request 에서 동일한 흐름을 실행합니다.
