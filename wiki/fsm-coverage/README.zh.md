# 有限状态机矩阵覆盖

仓库现在除了行覆盖率之外，还会度量语义层面的有限状态机覆盖率。矩阵测试驱动真实的 guard、存储层 CAS、事件处理函数或前端 composable action，并记录实际走过的路径。

## 覆盖维度

| 维度 | 含义 | 全量目标 |
|---|---|---|
| 状态 | 每个状态至少被观察一次 | `S` |
| 转移 | 每条 `(from, to)` 边至少被驱动一次 | `S x S` |
| 转移对 | 每个 `(s0, s1, s2)` 连续路径至少被驱动一次 | `S x S x S` |
| 事件 | 每条 `(state, event, next_state)` 路径至少被驱动一次 | `S x E x S` |

被拒绝的边只要测试断言了真实拒绝、no-op 或降级行为，也算完成覆盖。纯结果枚举、仅用于展示的镜像字段，以及 `BgStatus.UNKNOWN` 这类伪状态，只做状态 smoke 覆盖，不进入完整转移矩阵。

## 测试 helper

- 后端：`tests/support/fsm_matrix.py` 中的 `MatrixRecorder`。
- 前端：`client/app/composables/__tests__/helpers/fsm-coverage.ts`。
- 每个测试进程向 `temp/fsm-coverage/` 写入独立 JSON shard；split runner 与 Vitest 都使用唯一 shard 名避免互相覆盖。

## 棘轮门禁

`scripts/checks/check_fsm_coverage.py` 会合并 shard，并与 `scripts/checks/fsm_coverage_baseline.json` 比较。

- baseline 中不存在的新 FSM key 会失败。
- 任意维度的 covered 数下降会失败。
- covered 数上升会通过。
- `--update` 会显式重写 baseline，只能用于经过审查的覆盖提升提交。

## 命令

```bash
uv run --no-sync pytest -q -m fsm tests/agent/tools tests/checks/test_check_fsm_coverage.py
uv run --no-sync pytest -q -m fsm tests/test_fsm_secondary_matrix.py
uv run --no-sync pytest -q -m fsm tests/server/queue/test_user_input_queue_matrix.py
cd client && pnpm run test:fsm
uv run --no-sync python scripts/checks/check_fsm_coverage.py
```

专用 GitHub Actions workflow `.github/workflows/fsm-coverage.yml` 会在 `main` 与 `dev` 的 push / pull request 上运行同一流程。
