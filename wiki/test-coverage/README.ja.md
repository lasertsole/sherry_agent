# 五次元テストカバレッジ

行カバレッジは「その行が実行されたか」だけを表します。五次元のラチェットはその上に意味的なカバレッジを追加します。アサーションゲートはすべての PR で実行し、他の四つは夜間に実行します。

| 次元 | ゲート | ベースライン | ワークフロー |
|---|---|---|---|
| アサーション | `scripts/checks/check_assertion_coverage.py` | `assertion_coverage_baseline.json` | `ci.yml` |
| ミューテーション（実験的・ゲートなし） | `scripts/checks/check_mutation_coverage.py` | `mutation_coverage_baseline.json`（未初期化） | `mutation-coverage.yml` |
| シナリオ | `scripts/checks/check_scenario_coverage.py` | `scenario_coverage_baseline.json` | `scenario-coverage.yml` |
| 境界値 | `scripts/checks/check_boundary_coverage.py` | `boundary_coverage_baseline.json` | `boundary-coverage.yml` |
| 組み合わせ | `scripts/checks/check_combination_coverage.py` | `combination_coverage_baseline.json` | `combination-coverage.yml` |

## ラチェットの規則

`scripts/checks/ratchet_common.py` はシャードの読み込み、統合、比較を共通化します。すべてのゲートは同じ契約に従います。

- カバー済みの cell が消えたり、ベースラインを下回ったりしてはいけません。
- `category`、`layer`、`expected`、`kind` などのメタデータが変わってはいけません。
- 登録簿にない cell は暗黙に数えず、失敗として扱います。
- `--update` はベースラインを書き換えます。カバレッジを意図的に追加したレビューコミットでのみ使用します。

境界値ゲートは七つの例外カテゴリを必須とします：`null`、`oversize`、`concurrency`、`timeout`、`third_party`、`corruption`、`injection`。組み合わせゲートは 28 通りの設定ペアに加え、テナント、データバージョン、DB 状態の cell を要求します。シナリオゲートは登録簿を唯一の情報源とし、パッケージ E2E と実 LLM ランナーは明示的に指定された場合だけ必須です。

## レコーダーとマーカー

バックエンドの pytest は `tests/conftest.py` と `tests/support/marker_coverage.py` を使ってマーカーの cell を記録します：`scenario`、`boundary`、`combination`、`property`（hypothesis の不変条件は境界値シャードに書き込みます）。フロントエンドの Vitest は `client/app/composables/__tests__/scenario-setup.ts` で独自のシナリオシャードを書きます。

## コマンド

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

## ミューテーション診断（実験的・ゲートなし）

`mutmut` 3.10 は変異させたソースだけをサンドボックスにコピーします。本リポジトリの taskflow モジュールはコピーされない兄弟パッケージを読み込むため、実行が変異体とは無関係な理由で失敗することがあります。そのため `mutation-coverage.yml` はベストエフォートの診断のみで、通知を出すだけでラチェットは強制しません。また `check_mutation_coverage.py` は全ゼロのベースラインを拒否するため、変異ゼロが下限として固定されることはありません。互換性のあるランナーが利用できるまで、`ci.yml` のアサーションゲートが第 1 次元の強制チェックであり続けます。
