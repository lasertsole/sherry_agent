# 有限状態機械マトリクスカバレッジ

本リポジトリでは、行カバレッジに加えて意味的な有限状態機械のカバレッジも計測します。マトリクス試験は実際のガード、ストアの CAS、イベントハンドラ、フロントエンドのコンポーザブルアクションを駆動し、通った経路を記録します。

## カバレッジ軸

| 軸 | 意味 | 全量目標 |
|---|---|---|
| 状態 | 各状態を少なくとも一度観測する | `S` |
| 遷移 | 各 `(from, to)` 辺を少なくとも一度駆動する | `S x S` |
| 遷移ペア | 各 `(s0, s1, s2)` 連続経路を駆動する | `S x S x S` |
| イベント | 各 `(state, event, next_state)` 経路を駆動する | `S x E x S` |

拒否される辺も、実際の拒否・no-op・ダウングレード動作を検証していればカバレッジに含みます。結果列挙、表示用のミラー項目、`BgStatus.UNKNOWN` のような擬似状態は完全マトリクスではなく状態スモークのみを対象にします。

## テストヘルパー

- バックエンド：`tests/support/fsm_matrix.py` の `MatrixRecorder`。
- フロントエンド：`client/app/composables/__tests__/helpers/fsm-coverage.ts`。
- 各テストプロセスは `temp/fsm-coverage/` に独立した JSON シャードを書き込みます。split runner と Vitest は衝突しないシャード名を使います。

## ラチェットゲート

`scripts/checks/check_fsm_coverage.py` はシャードを統合し、`scripts/checks/fsm_coverage_baseline.json` と比較します。

- baseline に存在しない新しい FSM key は失敗します。
- いずれかの軸で covered 数が減少すると失敗します。
- covered 数が増加した場合は成功します。
- `--update` は baseline を明示的に更新します。審査済みの増加コミットでのみ使用してください。

## コマンド

```bash
uv run --no-sync pytest -q -m fsm tests/agent/tools tests/checks/test_check_fsm_coverage.py
uv run --no-sync pytest -q -m fsm tests/test_fsm_secondary_matrix.py
uv run --no-sync pytest -q -m fsm tests/server/queue/test_user_input_queue_matrix.py
cd client && pnpm run test:fsm
uv run --no-sync python scripts/checks/check_fsm_coverage.py
```

専用の GitHub Actions workflow `.github/workflows/fsm-coverage.yml` が `main` と `dev` への push / pull request で同じ処理を実行します。
