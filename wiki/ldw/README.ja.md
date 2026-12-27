# 🔁 LDW リプレイ

[English](README.md) · [中文](README.zh.md) · **日本語** · [한국어](README.ko.md)

> 検証済み TaskFlow 計画のワークフロー単位リプレイです。ステップ DAG は構造化メタデータへコンパイルされ、vendored の [langchain-dynamic-workflow](https://github.com/OWNER/langchain-dynamic-workflow) コアが内容ハッシュ journal で実行します。LDW リプレイが失敗すると、同じ検証済み DAG から新しい TaskFlow flow を自動的に作成し、成功した結果を journal へ書き戻します。

情報源: `vendor/ldw/**`、`agent/tools/ldw/**`、`agent/tools/subagent/ldw_shim.py`、`config/features/agent_side/ldw.py`、`tests/agent/tools/ldw/**`、`tests/full/test_ldw_real_plan_e2e.py`、`tests/agent/tools/subagent/test_ldw_shim.py`。

## 🎯 概要

LDW リプレイは、すでに TaskFlow で成功した計画の**第二の実行経路**です:

| 経路 | 粒度 | キャッシュ | トリガー |
|---|---|---|---|
| TaskFlow | step / subagent | evidence ledger + registry | 通常の計画実行 |
| PTC リプレイ | step 内のツール呼び出し | skill スクリプト | executor spawn のプリフィル |
| LDW リプレイ | step DAG | prompt + agent_type + model + schema で鍵付けした journal | リプレイ回数がしきい値に達した後の `workflow_replay` ツール |

LDW コアは `vendor/ldw/` に全体を vendored し、import 時に最小の `deepagents` stub を導入します。Sherry 自身の LangGraph leaf runnable を使うため、LDW の sandbox/leaf 構築モジュールは呼ばれません。

## 🧭 トリガーとツール

main agent には main-only の `workflow_replay` ツールがあります:

```json
{"action": "status", "variant_input": "", "flow_id": "", "plan_key": "", "force": false}
```

- `status` はリプレイ回数、最小しきい値、コンパイル済みスクリプトのパス、現在の session に読める TaskFlow DAG があるかを返します。
- `compile` は現在の TaskFlow flow DAG から `ldw__<plan_key>.py` を生成します。
- `replay` はリプレイ回数を増やし、`LDW["min_replays"]` 未満なら TaskFlow のまま、それ以上なら LDW を実行します。LDW の部分失敗は自動的に TaskFlow 降格へ入ります。
- 返り値の JSON は構造化されています: `status=ok|taskflow|degraded|partial|no_workflow|no_plan|disabled|error` と `failed_steps`、`journal_hits`、`leaf_calls`、`degraded`、該当する repair フィールド。`ok` は `ok`、`taskflow`、`degraded` で真です。todo 行に `flow_id` がない場合、計画解決はセッションの最新の非 superseded TaskFlow にフォールバックするため、明示的な `plan_key` でも解決できます。

リプレイしきい値は意図的に遅延させています。低頻度の計画が LDW の組み立てコストを払うことはありません。計画はしきい値（既定 3）に達した時点で現在の TaskFlow flow からコンパイルされ、skill review が事前にコンパイルするわけではありません。

`plan_key` は LDW では**タスク目標を考慮**します。リプレイ/コンパイル key は TaskFlow flow の `state.description` を計画 identity に混ぜます。同じ plan ファイルを共有する 2 つのタスクは、それぞれ別のリプレイ回数・journal・コンパイル済みスクリプトを持ちます。description が空なら従来のパス key のままです。知識ストア（handoff tree、skill review）はパスだけの identity を使い続けます——目標による分離は LDW のみです。古いパス key のスクリプトとカウンタはそのまま残り、無視されます。削除して構いません。

`variant_input` は現在のタスクの具体入力です。各 step の prompt に入るため journal key にも入り、同じ計画でも変体が違えば古いキャッシュに当たりません。step 接尾辞も `agent_type` の一部です。PTC スクリプトが step 単位だからです。

### ブロックモデル: flow と standalone todolist

`resolve_plan_knowledge(session_id)` は 0〜2 個の**独立した** item を返します。TaskFlow DAG と standalone todolist は決してマージされません。それぞれが目標を考慮した `plan_key`、LDW スクリプト、journal、リプレイ回数を持ちます。standalone todo は `executor` step（`step_id=todo-<todo_id>`、`depends_on=[]`）になり、目標テキストは先頭 3 件の todo 内容（最大 200 文字）です。`flow_id` 付き todo は除外され、関連済み step は flow 側だけで表されます。

3 つの `workflow_replay` action はすべてこの item 群を走査します。返る JSON は最初の item の既存トップレベルフィールドを保ちつつ `items: [{plan_key, source, ...}]` を追加します。`source` は `flow` または `todolist` です。`plan_key` を明示すると一致する item だけを処理します。両方が新しいタスクに一致した場合、それぞれ独立にリプレイされ、結果はリプレイ時に連結されます。コンパイル時に結合されることはありません。

## 🧱 コンパイルと成果物

`compile_plan_to_workflow(plan_knowledge)` は JSON 永続化可能なメタデータを返します:

```json
{"plan_key": "...", "flow_id": "...", "steps": [{"step_id": "step-1", "task_template": "...", "agent_type": "executor@step-1", "deps": [], "response_schema": null, "step_timeout_seconds": null, "retry_policy": null}]}
```

`build_orchestrate(meta, variant_input)` は LDW の `orchestrate` 呼び出し可能オブジェクトを作ります。各 `DagNode` は前駆結果を受け取り、prompt には `[Current task input]`、`[Hard constraints]`、`[Previous step results]` が入ります。これにより内容ハッシュ journal が変体や上流出力の変化でも正しくなります。schema 付き step は `ctx.agent(..., schema=...)` を呼び、leaf は自由文ではなく検証済みの構造化オブジェクトを返します。

成果物は所有 skill の最上位 `scripts/` に置きます:

```text
skills/auto/<owning-skill>/scripts/ldw__<plan_key>.py
skills/auto/<owning-skill>/scripts/ptc__<plan_key>__<step_id>.py
```

LDW スクリプトは `PLAN_KEY`、`REQUIRED_AGENT_TYPES`、`WORKFLOW_META` を Python モジュール定数として保存します。クロージャ、ソース文字列、`workflow.json` のサイドカーは保存しません。書き込み側は JSON テキストではなく Python リテラルを使います。`json.dumps` は小文字の `true` / `false` / `null` を出すため、`additionalProperties: false` を含む schema ではスクリプトが読み込めなくなるからです。ローダーはファイルを `exec_module` しません：3 つのリテラル代入だけを AST で解析し、それ以外（import、呼び出し、余分な名前）は拒否するため、改ざんされたスクリプトがオーケストレーターの権限で実行されることはありません。

## ⚙️ ランタイムと Journal

- `register_roster(meta, session_id)` は **step ごとに 1 つの builder** を登録します。builder により LDW は schema 束縛の runnable を要求でき、`agent_type` の step 接尾辞が journal と PTC 検索を step 単位に保ちます。
- leaf は実際の child 契約を再利用します。`_assemble_child_tools` がロール allow-list を適用し、executor 専用 PTC とプライベートな notes を追加します（検索面は `search_files`/rg）。システムプロンプトは共有サブエージェントビルダーから生成し、leaf 安全な節（rules、notes、file editing）だけを使い、announce の handoff JSON 契約は省きます。step に束縛された `skills` は `prepend_skills` でタスク prompt の先頭に置かれます。session id は runnable config を通り、共有グラフへ焼き込まれません。
- leaf グラフには**ミドルウェアチェーンがありません**。そのツール面は `guarded_face.guarded_tool_face` で包まれ、各呼び出しは実行前に `ToolGuardrails` と同じ高リスク判定表(操作台帳、キーワードレジストリ、記録済み承認)を通り、成功した台帳対象呼び出しは記録されます。ラッパーは各ツールの `name` / `description` / `args_schema` / `metadata` をそのまま保つため、ロールポリシー、構造化出力、PTC ツールマップは変わりません。通常のツールはメタデータで短絡します。拒否はツール結果テキストとして返り、そのステップが失敗して既存の auto-degrade が TaskFlow に渡します — そこでは通常の子が完全な承認フローを持ちます。`HIGH_RISK_GUARD["replay_path_gate_enabled"]`(既定 true)でラッパーを切れます。PTC プリランは**生の**ツールリストを受け取る点に注意: その内部呼び出しは PTC RPC ディスパッチ側でゲートされます。
- leaf のモデルはロール tier と `step_model` 上書きに従います。schema 付き leaf は thinking を強制 off にし、child agent の構造化出力の最終段と揃えます。
- journal miss のとき executor leaf はまず `run_ptc` でその step の PTC スクリプトを実行できます。PTC 失敗は `[PTC Pre-run Progress]` を追加して ReAct へ続行します。PTC の schema miss は失敗であり、成功にはなりません。
- `SRC_DIR/data/workflow_runs.db` の `SqliteWorkflowStore` がプロセス間再開を支えます。同じ prompt / agent_type / model / schema の再リプレイは journal 結果を返し、leaf 呼び出しはゼロです。各結果は `journal_hits` と `leaf_calls` を報告します。
- 計画ごとのロックが同時リプレイを直列化します。`LDW["real_replay_timeout_s"]` は 1 回の LDW 実行を制限し、タイムアウトはハングではなく失敗・降格候補になります。

## 🪜 自動 TaskFlow 降格

LDW 実行が失敗し `LDW["auto_degrade_enabled"]` が有効なとき、アダプターは**同じ検証済み DAG** から実行を再構築します。古い flow を reset したり再実行したりはしません。

1. 新しい `ldw-<plan_key の先頭 8 文字>-<8 文字 uuid>` TaskFlow flow を作り、元 flow がまだ存在すれば `resumed_from=<origin>` を付けます。
2. 非 None の LDW 結果をすべて DONE step として、合成 `ldw-journal:<flow>:<step>` child key と結果レコード付きで予置します。失敗または未完了の step だけが ready/blocked のままです。
3. ready step を通常の TaskFlow で dispatch するため、retry policy、schema gate、CompletionJudge、child 完了の意味は通常実行と完全に同じです。
4. `taskflow_wait_all` でフロー全体が停止するまで待ちます（auto-resume が結果を注入して次の波を進めます；settled child がまだ `dispatched` と表示される場合だけ `taskflow_resume` を呼びます）。タイムアウトまたは kill された child は failure として宣言されます。
5. すべて完了した flow は通常どおり finish します。finish 拒否や未完了作業がある場合は flow を終端（fail または cancel）し、活動中の孤児 flow を残しません。
6. 同じ prompt/agent_type/model/schema key で TaskFlow の成功結果を LDW journal へ書き戻すため、その変体の次の LDW リプレイはゼロ呼び出しになります。

step 失敗時は `repair_extraction` が replay flow の child handoff を読み、実際の成功経路と失敗分岐を計画知識へマージし、`success-steps.json` を永続化し、LDW スクリプトを再コンパイルします。Repair は fail-open です。永続化や再コンパイルのエラーは結果に返りますが、リプレイ自体をクラッシュさせません。PTC スクリプトは skill-review コンパイラの所有で、LDW repair は自分の成果物だけを再コンパイルします。

## 🔧 設定

| キー | 既定値 | 効果 |
|---|---|---|
| `LDW["enabled"]` | `True` | マスタースイッチ。False なら全リプレイを TaskFlow のままにします |
| `LDW["min_replays"]` | `3` | 計画が TaskFlow を離れて LDW スクリプトをコンパイルするまでのリプレイ回数 |
| `extraction.flow_extraction_enabled`（プリセットキャラクター → 詳細） | `True` | ユーザー向けコンパイルスイッチ（グローバル専用）。オフの間は `action=compile`、未作成スクリプトのコンパイル、修復時の再コンパイルを拒否。既存スクリプトの再生は可能 |
| `LDW["script_max_bytes"]` | `65536` | 1 つの `ldw__<plan_key>.py` の上限 |
| `LDW["journal_path"]` | `data/workflow_runs.db` | プロセス間 journal の位置 |
| `LDW["auto_degrade_enabled"]` | `True` | LDW 失敗後に TaskFlow replay flow を作成・駆動する |
| `LDW["repair_enabled"]` | `True` | 降格失敗後に repair 抽出 / 再コンパイルを行う |
| `LDW["real_replay_timeout_s"]` | `900.0` | 1 回の LDW 実行の実時間上限 |
| `LDW["max_failed_steps"]` | `5` | 失敗 step がこれを超えたら降格を拒否する |
| `PTC["ptc_prefill_enabled"]` | `False` | LDW leaf が使う任意の PTC スクリプトを有効化する |

## 🔒 制限

- これはリプレイ加速器であり、sandbox でも再試行エンジンでもありません。
- LDW leaf はロールのツールポリシーを継承します。LDW の sandbox/deepagents 経路は意図的に使いません。
- journal は**完全一致**です：`prompt` / `agent_type` / `model` / `schema` / `isolation` をハッシュし、変体が変われば再実行します。fuzzy マッチと prompt の空白/Unicode 正規化は意図的に行いません——step prompt は空白が意味を持つコードや構造化された上流結果を含みうるため、近い一致のキャッシュは誤った出力を下流に渡してしまいます。miss のコストは 1 回の実実行で、成功後に書き戻します。
- 計画や変体が変われば別の journal key になり再実行されます。古いスクリプトが現在の prompt より優先されることはありません。
- 再実行した失敗 step の副作用はロールバックされません。journal は以前成功した step だけをスキップします。
- 降格時に成功 step が再度 spawn されることはありません。失敗 step は TaskFlow の retry/judge に従い、LDW 独自の再試行ループはありません。

## 🗺️ テスト

| 領域 | テスト |
|---|---|
| Vendored コア import + DAG + journal + 失敗伝播 | `tests/agent/tools/subagent/test_ldw_shim.py` |
| メタデータ / 依存 / 変体 / schema prompt | `tests/agent/tools/ldw/test_compiler.py` |
| スクリプトリテラル / 往復 / 不安全 key | `tests/agent/tools/ldw/test_scripts.py` |
| しきい値 / SQLite journal / 自動降格 / standalone todo ブロック | `tests/agent/tools/ldw/test_replay.py` |
| Leaf ツール面 / schema / PTC 成功とフォールバック | `tests/agent/tools/ldw/test_leaf.py` |
| 降格の予置 / resume / journal 書き戻し | `tests/agent/tools/ldw/test_taskflow_adapter.py` |
| Repair マージ / 永続化 / 再コンパイル | `tests/agent/tools/ldw/test_repair.py` |
| Main-only ツール面、degraded 状態、`items` リスト | `tests/agent/tools/ldw/test_tool.py` |
| 実 TaskFlow + 実モデルリプレイ / 2 回目 / 降格 / repair / 実 agent | `tests/full/test_ldw_real_plan_e2e.py` |
