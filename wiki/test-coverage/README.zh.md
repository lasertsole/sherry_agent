# 五维测试覆盖

行覆盖只能回答「这一行是否执行过」。五维棘轮在其之上增加语义覆盖：断言门在每次 PR 运行，其余四道在夜间运行。

| 维度 | 闸门 | 基线 | 工作流 |
|---|---|---|---|
| 断言 | `scripts/checks/check_assertion_coverage.py` | `assertion_coverage_baseline.json` | `ci.yml` |
| 变异（实验性，非门禁） | `scripts/checks/check_mutation_coverage.py` | `mutation_coverage_baseline.json`（未初始化） | `mutation-coverage.yml` |
| 场景 | `scripts/checks/check_scenario_coverage.py` | `scenario_coverage_baseline.json` | `scenario-coverage.yml` |
| 边界 | `scripts/checks/check_boundary_coverage.py` | `boundary_coverage_baseline.json` | `boundary-coverage.yml` |
| 组合 | `scripts/checks/check_combination_coverage.py` | `combination_coverage_baseline.json` | `combination-coverage.yml` |

## 棘轮规则

`scripts/checks/ratchet_common.py` 是共享的 shard 加载、合并与比较实现。所有闸门遵守同一套约束：

- 已覆盖的 cell 不得消失，覆盖数不得低于基线；
- `category`、`layer`、`expected`、`kind` 等元数据不得漂移；
- 注册表中不存在的 cell 直接失败，而不是被静默计入；
- `--update` 会重写基线，只允许在明确新增覆盖的评审提交中使用。

边界门还要求七类异常场景齐全：`null`、`oversize`、`concurrency`、`timeout`、`third_party`、`corruption`、`injection`。组合门要求 28 个配置两两组合，以及租户、数据版本和数据库状态 cell。场景门以注册表为唯一事实源，打包 E2E 与真实 LLM runner 默认可选，只有显式指定时才强制。

## 记录器与标记

后端 pytest 通过 `tests/conftest.py` 和 `tests/support/marker_coverage.py` 记录 marker cell：`scenario`、`boundary`、`combination` 和 `property`（hypothesis 不变量写入边界 shard）。前端 Vitest 通过 `client/app/composables/__tests__/scenario-setup.ts` 写自己的场景 shard。

## 命令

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

## 变异诊断（实验性，非门禁）

`mutmut` 3.10 只把被变异的源码复制进沙箱。本仓库 taskflow 模块会导入未复制的兄弟包，因此运行可能因与变异体无关的原因失败。因此 `mutation-coverage.yml` 仅是尽力而为的诊断：只发出通知、不强制任何 ratchet，且 `check_mutation_coverage.py` 会拒绝全零基线，避免把零变异锁为地板。在兼容的变异运行器可用之前，`ci.yml` 中的断言门仍是维度一的强制检查。
