# 🧩 サブエージェント設計：二軸ロール、権限ガード、階層化された完了ゲート

[**English**](README.md) · [中文](README.zh.md) · [한국어](README.ko.md) · **日本語**

> 本稿は[サブエージェントシステム README](../../agent/tools/subagent/README.ja.md) の設計レイヤの姉妹編です。後者はランタイムと API のリファレンス——spawn パイプラインの各フェーズ、レジストリ状態機械、announce 配信、ツール schema、完全な設定表——です。本ページはロールモデル、spawn 権限ガード、四層の完了ゲートスタックの背後にある設計不変条件を述べ、各層が受け入れる失敗モードを明示します。

事実の出典：`agent/tools/subagent/**`（`types/`、`capabilities/`、`roles/`、`spawn/`）、`agent/tools/taskflow/evidence_collector.py`、`agent/tools/taskflow/self_eval.py` と `agent/tools/taskflow/tools/`、`agent/middlewares/subagent_completion_drain/`、`agent/middlewares/structured_output_inject/`、`config/features/agent_side/`。以下の記述はすべてこのコードに対して検証済みです。

## 目次

- [概要](#-概要)
- [二つの役割軸](#-二つの役割軸)
- [機能ロール：定義・読み込み・作用](#-機能ロール定義読み込み作用)
  - [定義ファイル](#-定義ファイル)
  - [フェイルオープンローダー](#-フェイルオープンローダー)
  - [ロールが駆動するもの](#-ロールが駆動するもの)
- [spawn 権限ガード](#-spawn-権限ガード)
- [完了判定器と goal loop](#-完了判定器と-goal-loop)
- [子エージェント・ハンドオフ](#-子エージェントハンドオフphase-1)
- [階層化された完了ゲート](#-階層化された完了ゲート)
- [他サブシステムとの関係](#-他サブシステムとの関係)
  - [合成集約](#-合成集約)
- [設定](#-設定)
- [テストマップ](#-テストマップ)
- [限界](#-限界)

## 🎯 概要

派遣された worker は、二つの異なる問いへの二つの直交する答えで記述されます：

1. **誰が spawn でき、何を制御できるか？**——**深度ロール**（`SubagentSessionRole`）。ネスト深度から導出され、spawn 権限と制御スコープを単独で決めます。
2. **どの種類の worker か？**——**機能モード**（`FunctionalRole`：`executor` / `explore`）。2 値のランタイムラベルです。両モードは同一のシステムプロンプト、完全なツール面、モデル族（`SUBAGENT_LLM_*`）を共有し、モードは実行時に executor 専用ツールをゲートし、タスクメッセージにラベルを付けます。

完了判定はその後、子実行から親ターンへと外側に積まれた四つの既定で有効な層で検証されます：子実行の完了判定器と goal loop、TaskFlow のステップ判定器、`taskflow(action="finish")` のフローゲート、そして親ターンの完了 drain プログラム的ゲートです。二つのロール軸とゲートスタックが本ページの主題です。API の詳細は[モジュール README](../../agent/tools/subagent/README.ja.md) にあります。

### 🧱 不変条件

完了ゲートは既定で有効で、`COMPLETION_JUDGE["enabled"]` と `EVIDENCE_RECONCILIATION["enabled"]` がマスタースイッチです。

1. **二つの軸は決して融合しない。** 機能ロールが spawn 権限を与えることはなく、深度ロールがツール許可リストやプロンプトを変えることもありません。すべての spawn で両者が合成されます。
2. **`executor` が既定モードです。** 機能ロールのヒントがなければ子は `executor` に解決され、共有デュアルモード定義を読み込みます。旧名 `general` / `researcher` / `librarian` は `executor` / `explore` に正規化されます。
3. **spawn 権限は二度にわたり深度でゲートされる**——組み立て時（ツールポリシーの交差）と、呼び出し時（ツール自身の中の権限チェック）。
4. **ロール派生はホップ単位の許可リストで、チェーンを辿らない。** 特化した親は自分のロールに加え、`SPAWN_ALLOWED_CHILD_ROLES` のエントリが列挙する読み取り専用の拡張を spawn できます。不変条件は単一ホップ（許可される親以外の子は書き込み能力を持ってはならない）であり、これが祖先走査なしで多段を安全にする理由です。
5. **完了ゲートは既定で有効。** スタックのどこにも有効/無効スイッチはなく、入力は予算と判定基準だけです。
6. **フェイルオープンはモデルエラー、解析不能な出力、利用不能な参照に限られ、否定的な判定には決して適用されない。** 解析済みの `RETRY`、`BLOCK`、失敗した証跡行は依然としてブロックします。
7. **子コンテキストは常に独立。** 子は自身の空のメッセージリストから始まり、親のトランスクリプトを継承せず、これを変えるモードも存在しません。
8. **完了キャリアは主張であり、検証済みの結果ではない。** 親ターンが受け取るのは子の自己申告です。セッションに合格証跡がなければ、drain ゲートが検証必須メッセージを追記します。

## 🧭 二つの役割軸

| 軸 | 解決元 | 決定するもの |
|----|--------|--------------|
| **深度ロール**（`SubagentSessionRole`） | ネスト深度 | spawn 権限、制御スコープ |
| **機能モード**（`FunctionalRole`） | 明示ヒント → `agent_id` 一致 → 設定デフォルト | ロール切替メッセージ、実行時ツールゲート、共有 LLM/ツール面 |

**深度ロール。** `resolve_subagent_capabilities(depth, max_depth)` は深度 `0` を `MAIN` と `ControlScope.CHILDREN` に、`depth >= max_depth` を `LEAF` と `ControlScope.NONE` に、その間を `ORCHESTRATOR` と `CHILDREN` に写像します。権限判定の唯一の述語は `can_spawn_children(role)` で、`MAIN` と `ORCHESTRATOR` にのみ真です。深度自体はまず実行レコードから、次にセッションキー内の `:subagent:` の出現回数から解決されます（`get_subagent_depth`）。`max_spawn_depth` の既定値は `2`、ハード上限も `2` です。

**機能モード。** `_resolve_functional_role(hint, agent_id)` は明示ヒント（未知なら警告後に次へ、旧名は移行）、`agent_id` 名、設定された `default_functional_role`、最後に `EXECUTOR` の順に試します。同梱の `executor` 定義は共有デュアルモードプロンプトで、`explore` は同じ定義のエイリアスです。モードは子エージェントの状態レジスタ（`FUNCTIONAL_ROLE`）と独立した内部ロール切替 HumanMessage（内容 `[Mode: EXECUTOR]` / `[Mode: EXPLORE]`、metadata の `provenance="role_switch"` と `run_mode`）に刻まれ、圧縮要約からは除外されます。タスク HumanMessage は純粋なタスク内容（`origin="user"`、`subagent_task=true`）のままです。

二軸は依然として直交します：深度 1 の `explore` は spawn 可能な `ORCHESTRATOR`（モード封じ込めの対象）であり、深度上限の `executor` は spawn 不可の `LEAF` です。

## 🧰 機能ロール：定義・読み込み・作用

### 📄 定義ファイル

組み込み定義はパッケージ内に同梱され、追跡・配布可能な形で `agent/tools/subagent/roles/definitions/<name>/AGENTS.md` に置かれます。任意のユーザー上書き（未追跡）は `workspace/subagent_roles/<name>/AGENTS.md` に置けます。解決順は**上書き → パッケージ既定 → なし**で、上書きディレクトリ名は設定可能です。各ファイルは YAML frontmatter（`name`、`description`、`model_tier`、`tools`）と、子プロンプトに追記される markdown 本文を持ちます。`tools: inherit` は「全ツール」に解決され、未知の `model_tier` は `inherit` にフォールバックします。

| モード | 用途 | 有効 LLM ティア | 共有ツール面 / 強制 |
|--------|------|------------------|------------------------|
| `executor` | 既定 worker。書き込み可能な実装とコマンド実行。読み取り専用 `explore` 子を追加 spawn 可能 | `auxiliary` | 完全なツール面：`read_file`、`write_file`、`patch_file`、`terminal`、`python_repl`、`execute_code`、`todo`、コードインテリジェンス/LSP、ast-grep、spawn、協調 |
| `explore` | 読み取り専用のコードベース・Web 調査 | `auxiliary` | 同じ登録面。`SubagentToolRoleGate` が `write_file`、`patch_file`、`python_repl`、`execute_code`、書き込む `lsp_rename(dry_run=False)` / `lsp_format(write=True)` を拒否 |

旧名は入力境界で正規化されます：`general` → `executor`、`researcher` / `librarian` → `explore`。同梱定義は共有デュアルモードの `executor` 1 つ（`explore` は別名）で、`workspace/subagent_roles/<mode>/AGENTS.md` による上書きは可能です。

**共有ツール面と実行時ゲート。** どちらのモードの子も ast-grep `ast_grep_search` / `ast_grep_rewrite`、tree-sitter コードインテリジェンス一式（`explore`、`callers`、`callees`、`impact`、`path`、`semantic_code_search`）、9 個の LSP ツール（`lsp_hover` 含む）、`execute_code`（PTC）、spawn ツール、opt-in 協調ツールを受け取ります。ツール metadata は `subagent_roles`（`["executor"]`、`["executor", "explore"]`、省略 = 両方）を宣言します。`SubagentToolRoleGate`（child binding 4、ToolGuardrails の前）が状態レジスタから現在モードを読み、拒否時に現在モードと対応ロールをエラーに含めます。両モードはプロンプトとモデル設定を共有してプレフィックスキャッシュを同一に保ち、各実行は独立したロール切替 HumanMessage で `[Mode: EXECUTOR]` / `[Mode: EXPLORE]` を載せ、タスクメッセージ内にはタグを入れません。

**LLM 族。** `SUBAGENT_LLM_*` が両モード共通の唯一のモデル族です。旧ロール別環境変数（`EXECUTOR_LLM_*` / `RESEARCHER_LLM_*` / `LIBRARIAN_LLM_*` / `EXPLORE_LLM_*`）は移行フォールバックとしてのみ読みます。
共有ツール面には 9 個の LSP ツールすべてが含まれます：`lsp_goto_definition`、`lsp_find_references`、`lsp_workspace_symbol`、`lsp_call_hierarchy`、`lsp_rename`、`lsp_diagnostics`、`lsp_format`、`lsp_status`、`lsp_hover`。

### 🛡️ フェイルオープンローダー

`load_role_definition(role)` は候補パスを順に辿り、最初に存在するファイルを解析し、あらゆる失敗で `None` を返します：ファイルが無い、frontmatter が無い/閉じていない、frontmatter がマッピングでない、`tools` 値が不正、ファイルが読めない。解析失敗ごとに警告が記録され、呼び出し側は `None` を共有 EXECUTOR 定義として扱います。ローダーがフェイルオープンになるのは*モデル・ファイル・解析*の問題に対してのみであり——壊れた定義が特権的な定義に変わることは決してありません。`load_all_role_definitions()` は結果をプロセス内でキャッシュします。ワークスペース上書きを編集した後は `invalidate_role_cache()` を呼んでください。

### ⚙️ ロールが駆動するもの

**LLM 選択。** セッション モデル プロファイル（executor）が最優先で、子の `max_output_tokens`（既定 8192）も保持します。次に明示 `model_override`、次に設定済み `SUBAGENT_LLM_*` 族、次にロールの `model_tier`、最後に深度ロール（ORCHESTRATOR → メイン LLM、LEAF → 補助 LLM）です。両モードは同じリゾルバとモデル設定を使います。

```text
セッション モデル プロファイル（executor、独自の max_output_tokens、既定 8192）
  └─► 明示的な model_override
        └─► 設定済み SUBAGENT_LLM_* 族
              └─► 機能ロールの model_tier（"auxiliary"）
                    └─► 深度ロール（ORCHESTRATOR → メイン LLM、LEAF → 補助 LLM）
```

**システムプロンプト。** 両モードは同じデュアルモード `executor` 定義を読み込み、`## Your Role` にロール行を加え、定義本文を `## Role Instructions` として追記し、タスク非依存の静的節に `## Task Tracking` を含めます（2 ステップ以上は必ず `todo`、完了で `done`、圧縮後に再読、EXPLORE モードでは確認済み/未確認のファイルとシンボルも追跡）。システムプロンプトはモード非依存でバイト安定です。モードラベルは独立したロール切替 HumanMessage にのみ置き、システムプロンプトやタスクメッセージには置きません。`SubagentPromptContext(has_todo_tool=False)` でツールを持たない呼び出し元の節を抑制できます。タスク非依存の静的節には `## Notes (private model-only state)` も含まれ、セッション単位の `notes` / `notes_inspect` ツール（仮想パス、1 ファイル 1 MB 上限、ユーザーへ開示しない）を説明します。

**ツールポリシー。** 両モードが登録済みの完全な子ツール面を受け取ります。spawn ごとの `extra_tools` は追加され、無条件 `main_only` メタデータゲートと `SubagentToolRoleGate` の実行時判定を受けます。`todo` は `scope=both` で両モードから利用可能です。両モードはプライベートな `notes`（write/append）と `notes_inspect`（read/search/list）ツールも受け取ります。ノートは `APP_HOME/plan_notes/<session>/` に永続化され、圧縮後に 4 KB のスレッドヒントとして再注入されます。

**圧縮。** 要約ミドルウェアはロール切替メッセージ（内部制御信号）を要約から除外し、その `run_mode` メタデータはモード遷移の追跡にのみ使い、現在 run のモードを完全に要約し、別モードの AIMessage ツール呼び出しを `[MODE executed: names — details omitted]` に畳み、別モードの ToolMessage をスキップします。これにより同一セッションを共有する EXPLORE ステップに書き込みツールのノイズが再注入されません。

**スキル可視性。** 子ツールには `caller_scope` の隣に `metadata["caller_role"]`（`executor` / `explore`）が付きます。`skill_list` と `skill_view` は frontmatter の `roles: [...]` にそのモードが含まれないスキルを隠します。`roles` のないスキルは全モードに可視で、メインエージェントはチェックを省略します。`roles:` 内の旧名は正規化されます（`general` → `executor`、`researcher` / `librarian` → `explore`）。`skill_view` は対象の SKILL.md を直接読むため同じゲートを適用し、delegate の `load_skills` 検証も同一フィルタを使います。組み込みのタグ：`multimodal_rag` / `llm_wiki` は executor から隠れ（`explore` には可視）、`bugfix-contract` は executor のみ、マルチメディア連鎖と `code_wiki` は全可視のままです。

## 🔒 spawn 権限ガード

深度に基づく spawn 権限は二つの独立した地点で執行されるため、単一のリークで昇格することはありません（機能ロールの封じ込めは 3 つ目の直交ゲートです——下の注記を参照）：

- **組み立て時（主ゲート）。** 最終的な許可リストがロール許可リストと `extra_tools` から構築された後、Phase 8.6 がそれを `can_spawn_children(role)` と交差させます：spawn できないロールでは `sessions_spawn` と `sessions_yield` がリストから剥がされます。継承モードではリストが空で既定の拒否リストが既にこのペアを塞いでいるため、交差はそこでは無操作です。
- **呼び出し時（多層防御）。** `check_spawn_permission(session_id)` はまず正規の呼び出し元キーを解決し（子と swarm のキーはそのまま、それ以外の id には `agent:main:session:` を前置）、次に深度を解決し（実行レコード優先、セッションキー形状が次点）、最後に深度ロールを解決して spawn 不可の呼び出し元を拒否します。`(allowed, reason)` タプルを返し、決して例外を投げません。ツールは既存の文字列契約を通じて拒否を描画します。

```text
組み立て：最終許可リスト ∩ can_spawn_children(role)   → sessions_spawn / sessions_yield を剥がす
呼び出し：check_spawn_permission(session_id)          → "status=forbidden"、例外は投げない
```

呼び出し時のガードは `sessions_spawn`（昇格経路）をツール側とランタイム spawn ラッパーの両方で支えます。`sessions_yield` は組み立て時の剥がしのみで保護されます。

**機能モードの封じ込め（3 つ目・直交するゲート）。** 深度は子が spawn を*行えるか*を決め、封じ込めは*どのモード*を spawn できるかを決めます。`_check_role_containment`（`spawn/core.py`）は要求元自身の run レコードだけを見て（単一ホップ、祖先チェーンは辿りません）、`SPAWN_ALLOWED_CHILD_ROLES`（`types/functional_role.py`）を参照します：`executor` は `executor` / `explore`、`explore` は `explore` のみを spawn でき、エントリがない場合は同モードのみ、`MAIN`（run レコードなし）は無制限です。多段の安全性は単一ホップ不変条件に依り、許可される親以外の子は読み取り専用なので、書き込みモードは読み取り専用モード経由で書き込みモードに到達できません。許可されないモードは拒否され（決して黙って付け替えられません）、エラー文が許可集合と出口を示します：`Pass functional_role="<one of the allowed modes>"; use a main agent to spawn a different mode.`
## 🧩 ストラテジ表とガード付き状態遷移

2 つの状態判断を明示的なオブジェクトにしました(2026-11-09 設計監査):

- **構造化出力の降格**は `agent/tools/subagent/model_caps.py` の
  `StructuredOutputStrategy`(`level`、`label`、`sends_json_mode`、
  `thinking_off`、`local_validation_fatal`)。spawn 経路は永続化された整数を
  `strategy_for()` で一度解決し、フラグを読みます。整数はディスク上の互換形式
  のままですが、呼び出し側は `level >= 1/2` を比較しません。永続化エントリは
  `escalated_at` と `reprobe_count` も保持し、`get_level` は 24 時間 → 48 時間
  → 7 日で 1 段階戻します。`confirm_level` は spawn がその下位レベルで成功した
  時点で確定し、一時的な 429 / レート制限 / タイムアウト / 接続エラーでは降格
  しません。システム設定 → モデル設定から
  `GET|DELETE /sherry-config/model-caps` で一覧表示・消去できます。
- **完了配信**は単一の遷移表
  (`registry/delivery_state.py::_ALLOWED_TRANSITIONS`)を通ります。すべての
  `mark_delivery_*` は `transition_delivery()` を呼ぶため、`DELIVERED` と
  `DISCARDED` は終端であり、不正な辺は `InvalidDeliveryTransitionError` を送出します。
  同状態への遷移はクラッシュ復旧のため冪等です。

## 🧱 spawn リクエスト、モジュール分割、完了イベント

2026-11-10 の設計監査は挙動を変えずに spawn を再構成しました:

- `spawn/request.py::SpawnRequest` はオーケストレーションが受け取る不変の
  リクエストです。`spawn_subagent_direct(request=None, **legacy)` は
  `from_legacy` で従来のキーワード引数呼び出しを維持します。
- `spawn/core.py` は 732 行のファサードになり、各フェーズは `handoff.py`、
  `validation.py`、`isolation.py`、`child_agent_factory.py`、`lifecycle.py`、
  `ptc_prefill.py` に移動しました。ファサードは旧 import の全名前を
  re-export します。
- 子の完了はイベント駆動です。終端遷移が
  `registry/completion_events.py`（基盤 `runtime/event_wait.py`）で publish
  され、`taskflow_wait_all` が起床します。従来の poll 間隔は取りこぼし用の
  フォールバックとして残ります。

## 🧪 完了判定器と goal loop

完了判定器（`spawn/completion_judge.py`）はサブエージェント層のゲートです。温度 `0` の補助 LLM が、タスク、子の最新応答（`8000` 文字に切り詰め。これは未設定時の旧基準で、serving model の出力予算に応じて拡大縮小します）、子セッションの検証証跡サマリ、そしてタスクの受け入れ基準を受け取り、`DONE`、`CONTINUE`、`DRIFTED` のいずれかを一文の理由とともに返します。`CONTINUE` は短い継続プロンプトを、`DRIFTED` は `drift_correction` 指示を運びます。解析は段階的に安全側へ倒れ——まず JSON 修復、次に正規表現スキャン——モデルエラーや使用不能な出力は明示的なフェイルオープン理由とともに `DONE` として確定します。

**タスクの固定（アンカリング）。** 子のタスクは system prompt ではなく最初のタスク `HumanMessage`（`metadata.origin="user"` と `subagent_task=true` 付き）で渡されます。system prompt はタスクを含まず、再利用される子セッションのステップ間でバイト安定です。spawn 時に完全な最終 `user_message` も子の state register の `subagent_current_task` キーへ二重書き込みされ（`run_id` / `flow_id` / `step_id` を含み、非 TaskFlow 子では flow/step が空）、初期タスクメッセージにも対応する `task_run_id` / `task_flow_id` / `task_step_id` metadata が付きます。圧縮後は summary pair の後に現在 run のスナップショットを再構築し（`task_snapshot=true`）、現在の元 anchor が preserved tail に残っていれば重複せず保持し、古い step は履歴としてのみ残して再注入しません。state のない旧セッションは最後の `subagent_task` 付きメッセージにフォールバックします。spawn 時にタスクから抽出した規範的な条項は子の state register の `subagent_task_acceptance` キーに二重書き込みされ、判定器に提示されます。子セッション状態の解放時にこのキーは削除されます。

goal loop は予算が 1 ターンを超えるすべての spawn で実行され、`COMPLETION_JUDGE["goal_max_turns"]`（既定 `5`）を予算とし、最初のターンも算入します。spawn ごとの `goal_max_turns` パラメータがこれを上書きします。`CONTINUE` のとき、判定器のプロンプトは**同じ checkpoint スレッド**上の次の `HumanMessage` として注入されるため、継続は新しい会話ではなく同じ子会話を延長します。

```text
ターン 1 ─► 判定器 DONE ────────────────────────────────────► 確定
         ├─► 判定器 CONTINUE（continuation_prompt）─► ターン 2 ─► 判定器 …
         └─► 判定器 DRIFTED ─► drift_correction（タスク＋受け入れ基準）を注入 ─► ターン 2 ─► 判定器 …
                （DONE、継続プロンプトが空、または turns_used == goal_max_turns まで繰り返し）
```

`DRIFTED` は直近の作業が元のタスクに寄与しない場合を指します（ファイルを読むなどの準備作業は `CONTINUE`／`DONE` のまま）。漂移すると、`metadata={"internal": true, "provenance": "drift_correction"}` 付きの修正指示 `HumanMessage` が注入され、タスクと受け入れ基準（または判定器自身の修正テキスト）を引用します。漂移カウンタは間の `CONTINUE` をまたいでもリセットされず蓄積します。3 回の漂移で `error="task_drift_3_times"` とともに `BUDGET_EXHAUSTED` が報告されます——ターン予算ゲートより前に判定されるため、最終ターンの漂移が単なる枯渇と誤表示されることはありません。`goal_max_turns` を使い切っても `DONE` 判定がなければ、実行は `BUDGET_EXHAUSTED` として確定し `error="goal_loop_budget_exhausted"` が記録されます——子は作業したが完了を証明できなかった状態です。継続プロンプトが空の場合もループは終わります。予算 `1` では子は単一ターンのまま、つまり判定器は一切呼ばれません。旧 run 単位上限は削除されました。継続ターン（goal-loop の `CONTINUE`/`DRIFTED` と steer）は `CONTINUATION_TURN` を設定し、`before_agent` は `iteration_budget_used` とブースト済みの `iteration_budget` をリセットせず保持します。継続開始時の残り予算が元の上限の 50% 以下なら、`try_continuation_boost` が 3 回の逓減ブースト（base、ceil(2/3 base)、ceil(1/3 base)、上限 1.5x：explore 120->180、executor 150->225）を加えます。連続する長い結果の類似度が >80% ならブーストを拒否します。ブーストなしで `used >= cap` なら、ループは `BUDGET_EXHAUSTED` と `error="goal_loop_budget_exhausted_no_boost"` で確定します。

## 🤝 子エージェント・ハンドオフ（Phase 1）

各子エージェントは **1 つの JSON オブジェクト**封筒を返します。
provider が強制するエンベロープは `status`、`summary`、`details`、`errors`、`next_steps` と、
**その層自身**の 5 つの経験フィールドを持つ `handoff` サブオブジェクト — `task_understanding`、
`discovered_hard_constraints`、`locked_decisions`（{decision, reason}）、
`failed_branches`（{branch, failure_reason}）、`success_steps`
（{step, tool, params, outcome}）— を含みます。`inject_handoff_and_result_into_schema` が
ステップの業務 `output_schema` にエンベロープをマージし、
`StructuredOutputInjectMiddleware` が子の各モデル呼び出しでそれを維持します。
レベル 0 ではエージェント作成時にマージ済み schema を宣言し（LangChain 1.3 の
ToolStrategy は構造化ツールの事前宣言が必要）、provider が強制するため handoff は
失われません。レベル 1/2 は JSON mode＋prompt 誘導を保ち、実行後にマージ schema で
検証します。schema 付きステップの保存結果は元の業務フィールドだけに削減され
（エンベロープと `handoff` を除去）、TaskFlow resume は元の schema で検証できます。

完了時に `_extract_handoff_json` が JSON の `handoff` サブオブジェクトを読み
（旧来の最後の fenced ```json ブロックにも後方互換）、5 フィールドを
`run.completion.handoff` に保存します。メタデータ（`depth`/`agent_label`/`outcome`/
`children`）はモデルからは受け取らず、コードが注入します。run レコードは spawn 時の
TaskFlow 座標（`step_id`/`flow_id`）も持ち、親への配送は完全な結果ではなく JSON の
`summary`/`status`/`details` を描画します。

plan 抽出は子孫 run のハンドオフを読み、**現在の** plan スナップショットで
フィルタします（cancelled の todo / superseded の flow はその run を除外。
`resolved_position` は `step_id` を todo の**現在**位置へ再マップし、
`step_id - 1` は使いません）。層ごとの木に組み立て（親が除外された孤立ノードは
ルートに昇格）、深さ優先で `failed_branches` / `success_steps` / `hard_constraints` /
`locked_decisions` に平坦化し、各項目に `source` ラベル
（`depth-1:label > depth-2:label`）を付けます。生のマージ済みツリーは抽出 LLM の
**前**に `handoff-tree.json` へ書き込まれ（原子的・冪等上書き）、中断しても
失われません。LLM の `plan-summary.json` はその上の第二層（非可逆）です。
`knowledge(action="read", layer="handoff")` が生ツリーを返し、システムプロンプト
の知識ブロックには 1 行のカウント（失敗ブランチ / 成功ステップ / ハード制約）が追加されます。

子エージェントの要約器はハンドオフを圧縮越しに保持します。`SummaryDoc` に
`failed_branches`（`failed_branches_max_items` で上限）と `success_steps`
（`success_steps_max_items` で上限。探索中の暫定項目は方針確定後に最終の
curated 直行パスへ置換）を追加し、`constraints` のルールは HARD 制約を先に
書くよう指示し、各サブエージェントの要約は**深さ連動**
予算を使います — `summary_total_max_tokens_base`（5000）に、最深層より上の
各層ごとに `summary_total_max_tokens_depth_step`（1000）を加算 — メイン
エージェントは従来の 4000 のままです。

## 🚦 階層化された完了ゲート

完了ゲートは既定で有効で、`COMPLETION_JUDGE["enabled"]` と `EVIDENCE_RECONCILIATION["enabled"]` で判定器と目標ゲートを無効化できます。

四つのゲートが子実行から外側へ積まれます。四つとも既定で有効です。`COMPLETION_JUDGE["enabled"]` と `EVIDENCE_RECONCILIATION["enabled"]` で判定器と目標ゲートを無効化できますが、通常の入力は予算と判定基準です。

| # | 層 | ゲート | 必要な入力 | フェイルオープン時の挙動 |
|---|----|--------|------------|--------------------------|
| 1 | 子実行 | 完了判定器 + goal loop（`spawn/completion_judge.py`） | タスク、最新応答、証跡サマリ；予算 `goal_max_turns`（既定 `5`） | モデルエラー / 解析不能 → `done` |
| 2 | ステップ | CompletionJudge の統一完了ゲート（`spawn/completion_judge.py`）+ 決定的 handoff 事実確認（`evidence_collector.py::verify_step_evidence`） | ステップの `judge_criteria` / `validation_criteria`（基準を持つステップは `run.completion.judge_verdict` / `judge_feedback` を読む） | 判定欠落 / `continue` / `drifted` → `COMPLETION_JUDGE["on_judge_error"]`（既定 `block`）；モデルが `failed` を返しても防御的に `done` へフォールバック |
| 3 | フロー | `taskflow(action="finish")` のゲート dag_completeness / unresolved_steps / evidence_reconciliation（`agent/tools/taskflow/tools/taskflow_finish.py`） | DAG 状態とフロー証跡 | 台帳が読めない → 通す |
| 4 | 親ターン | 完了 drain のプログラム的ゲート（`agent/middlewares/subagent_completion_drain/`） | セッションの検証証跡サマリ | 参照失敗 → ゲートを省略 |

**第 2 層——CompletionJudge。** 独立したステップ単位の LLM 判定器はもう存在しません。CompletionJudge はすべてのサブエージェントの統一完了ゲートです：まず決定的な handoff 事実確認と4 つのチェック（`evidence_collector.py::verify_step_evidence`：宣言ファイルと shadow git の dirty_paths、データソース宣言と trajectory のツール呼び出し、`expected_evidence_chain` のカバー、`allowed_paths` の編集境界と想定外の影響）を行い、その後オプションの補助 LLM による意味判定（`done` / `continue`；プロンプトは `failed` を禁止し、モデルが返しても防御的に `done` へ強制）を出します。硬い事実矛盾は **LLM を呼ばずに** `FAILED` とフィードバックを直接返します。`taskflow(action="resume")` が子結果を注入した後、基準を持つステップは `run.completion.judge_verdict` / `judge_feedback` を読みます：`done` は通過、`failed` はフィードバック付きで再ディスパッチし、リトライ回数が `COMPLETION_JUDGE["max_retries"]`（既定 `2`）に達するとブロック、欠落 / `continue` / `drifted` は `COMPLETION_JUDGE["on_judge_error"]`（既定 `block`）に従います。CompletionJudge は証跡台帳を**消費しません**——その照合は Gate C の役割です。

**第 3 層——フローゲート。** `taskflow(action="finish")` は次をすべて満たすまで `DONE` への遷移を拒否します：dag_completeness が全ステップを `done` または `blocked` と見なし、unresolved_steps がブロック済みステップを見ず、evidence_reconciliation が `FAIL` や `[stale]` のフロー証跡を見ません（加えて、`description` を持つフローのステップ数が `EVIDENCE_RECONCILIATION["min_steps"]` 以上のときだけ走るオプトインの読み取り専用ライトフォークによる evidence_reconciliation Phase 2 確認）。

**第 4 層——親ターンゲート。** drain が待機中の完了キャリアを注入するとき、親セッションの証跡も検査します。キャリアはそのまま注入され、セッションに合格証跡が無ければ検証必須メッセージがその後ろに追記されます。この検査は無条件で——どの設定でも無効化できず——証跡参照自体が利用不能なときにのみフェイルオープンします。読むのはフローゲートと同じ無効化マークです：`[stale]` や `[broken]` の行は合格ではなく、後続の書き込みで無効化された子の作業を検証済みとして drain することはできません。

**完了の合流とクラッシュ復旧。** 同じ TaskFlow にまだ `DISPATCHED` のステップがある間、`delivery.py` は EventBus dual-path と auto-turn をスキップして完了を steering queue に積みます。最後の完了だけがメインエージェントを 1 回起こし、第 4 層の drain が待機中のキャリアを 1 回のモデル呼び出しでまとめて注入します。スイーパーは子実行が TERMINAL になってから `TASKFLOW_INFRA["dispatched_orphan_grace_s"]`（300 秒）を超えた `DISPATCHED` ステップを `child_dead_after_grace` で失敗にし、`pending_injections` は消費済み墓標を 500 件に制限して重複が drain 済み run を復活させないようにします。レコードは `flow_id` を持ち、計画/TaskFlow の削除・剪定（およびセッション掃除）時に一致する行を墓標ごと削除します。

**再起動の意味論。** 再起動を越えて生き残るタスクは無いため、ディスクから復元された RUNNING run は `pause_reason=process_restart` 付きの TIMEOUT として終端化されます（RUNNING のままにすると、すべての生存判定が子を生きていると信じます）。また、永続化された単調タイムスタンプは復元点へ再基準化されます——前のプロセスの値は数時間前にも未来にも読め、各期限判定を静かに無効化していたためです。配信は PENDING のまま残り、sweeper の未配信走査が告知するので、所有する step は DISPATCHED のまま留まらず結果を知ります。INTERRUPTED の run を kill した場合も、ここでセッション単位のガード状態を解放します：`finally` でそれを行う生きた子エージェントはもう存在しません。

解析された否定的判定は常にブロックします：フェイルオープンが覆うのはモデルエラー、解析不能な出力、利用不能な参照であり、実際の `failed` 判定や失敗した証跡行ではありません。ゲート内部の詳細（ブレーカー閾値、announce 再試行、証跡台帳）は[暴走ループ防止 README](../loop-prevention/README.ja.md) と[長期タスク README](../long-running-tasks/README.ja.md) にあります。

## 🔗 他サブシステムとの関係

| サブシステム | この境界を越えるもの | 詳細 |
|--------------|----------------------|------|
| TaskFlow エンジン | ステップディスパッチ、`judge_criteria`、`expected_evidence_chain`、`allowed_paths`、`aggregate_deps`、フローゲート dag_completeness / unresolved_steps / evidence_reconciliation（+ 読み取り専用ライトフォーク evidence_reconciliation Phase 2） | [長期タスク](../long-running-tasks/README.ja.md) |
| 暴走ループ防止 | 完了ゲート、判定器予算、drain と announce の再試行挙動 | [暴走ループ防止](../loop-prevention/README.ja.md) |
| コンテキストエンジン | 子のトランスクリプトは `MessagePersistenceMiddleware` により MesMemory へ永続化される（子セッション削除時にセッション単位行は削除される）。完了キャリアも同様 | [Context Engine README](../../context_engine/README.ja.md) |
| ランタイムレーン | `SUBAGENT` レーンが同時子実行を制限；超過 spawn は `PENDING` で待機 | [暴走ループ防止](../loop-prevention/README.ja.md) |
| メモリストア | 非空 drain は共有 SQLite メモリストアを再読み込み（`load_from_store()`、フェイルオープン）。書き戻しはありません | [サブエージェントシステム README](../../agent/tools/subagent/README.ja.md) |

### 🧵 合成集約

`taskflow(action="run_task", aggregate_deps=True)` は合成ステップを印付けし、ディスパッチされるタスクテキストに依存ステップの記録済み結果を載せます。フラグはステップに保存され、`build_task_with_dep_results(step, steps, results)` が `depends_on` 順に `## Upstream Results` ブロックを追記します。各依存につき `### {step_id}` 節を一つ、依存の `child_session_key` をフローの `{child_session_key, result, result_hash}` レコードと照合します。記録が無い依存は `no result recorded` プレースホルダを寄与します。集約はディスパッチや再試行のたびに安定したレコードから再導出されるため、保存済みステップタスクが書き換わることは決してありません。フラグが無ければタスクテキストは不変です。完全な挙動は[長期タスク README](../long-running-tasks/README.ja.md) にあります。

## ⚙️ 設定

| つまみ | 場所 | 既定値 | 効果 |
|--------|------|--------|------|
| `goal_max_turns` | `config/features/agent_side/completion_judge.py` | `5` | goal loop のターン安全網（最初のターンを含む。継続ブーストが主な予算制限） |
| spawn ごとの `goal_max_turns` | `sessions_spawn` パラメータ | `None` → 設定値 | 単一 spawn の予算を上書き |
| spawn ごとの `run_timeout_seconds` | `sessions_spawn` パラメータ / `SubagentConfig.run_timeout_seconds` | `600` 秒 | 実行**とそのサブツリー**のウォールクロック上限：実行に凍結され、子孫は親の残り予算で上限化（1 秒の即時失敗フロア）；OK 以外で終わった親は生存中の子孫をカスケード kill |
| `max_retries` | `config/features/agent_side/completion_judge.py` | `2` | TaskFlow resume がステップをブロックする前に `FAILED` 判定を再試行する回数 |
| `default_functional_role` | `SubagentConfig` | `"executor"` | ヒントも `agent_id` 一致も解決しない場合のフォールバックモード |
| `roles_override_dir_name` | `SubagentConfig` | `"subagent_roles"` | 任意のロール上書きを置くワークスペースディレクトリ |
| `max_spawn_depth` | `SubagentConfig` | `2` | ロールが `LEAF` に反転する深度（ハード上限 `2`） |
| `verify_commands` | `config/features/agent_side/evidence_ledger.py` | test / lint / build / typecheck / format のコマンド群 | 検証証跡として自動記録されるコマンド |
| `result_text_caps` | `agent/tools/subagent/output_caps.py` | 旧値 | 設定された serving model の出力予算 `W` により、保存/配信/要約/判定/読み戻しの上限を `W/8000` で拡大縮小します。未設定なら旧値のままです |
| `role_profile_max_output` | `AGENT_CONFIG.subagent_models[role].max_output_tokens` | `8192` | ロール モデル プロファイル自身の出力上限（10 進文字列、最低 8K）。子エージェントのリクエストと結果テキスト上限の両方に使われ、MAIN 環境予算とは独立です |
| `executor_max_iterations` | `config/features/agent_side/iteration_budget.py` | `150` | executor 子エージェントのターンごとのモデル呼び出し予算（ツール結果は無料）。他のサブエージェント ロールは `explore_max_iterations=120` のままです。`iteration_budget_sub` は既定値 150 で、実効上限を制限します |

## 🗺️ テストマップ

| 領域 | テスト |
|------|--------|
| ロール enum とローダー | `tests/agent/tools/subagent/types/test_functional_role.py`、`tests/agent/tools/subagent/roles/test_loader.py` |
| ロール駆動の spawn 挙動 | `tests/agent/tools/subagent/spawn/test_functional_role_integration.py`、`tests/agent/tools/subagent/spawn/test_system_prompt_role.py` |
| spawn 権限ガード | `tests/agent/tools/subagent/test_spawn_privilege_guard.py` |
| 機能ロールの封じ込め | `tests/agent/tools/subagent/test_spawn_role_containment.py` |
| 完了判定器と drain | `tests/agent/tools/subagent/test_completion_judge.py`、`tests/agent/tools/subagent/test_completion_drain.py` |
| 親ターンゲート | `tests/agent/middlewares/test_completion_drain_gate.py` |
| 完了判定器 / ステップ証跡 | `tests/agent/tools/subagent/test_completion_judge.py`、`tests/agent/tools/taskflow/test_evidence_collector.py`、`tests/agent/tools/taskflow/test_resume_with_judge.py` |
| フローゲート | `tests/agent/tools/taskflow/test_finish_gate.py` |
| 合成集約 | `tests/agent/tools/taskflow/test_synthesize.py`、`tests/agent/tools/taskflow/test_synthesize_e2e.py` |

## ⚠️ 限界

- CompletionJudge は判定器内部で設計上フェイルオープンです：到達不能または解析不能なモデルは `done` として確定します。TaskFlow のステップゲートでは、判定の欠落 / `continue` / `drifted` は `COMPLETION_JUDGE["on_judge_error"]`（既定 `block`）に従い、決定的な硬い矛盾だけが `failed` を生みます。モデル呼び出しの可用性が厳格さに優先します——詰まった判定器が実行を閉じ込めてはなりません。
- `goal_max_turns` が `1` の子は単一ターンとなり、その spawn では完了判定器が呼ばれません。
- 呼び出し時の権限ガードが支えるのは `sessions_spawn` です；`sessions_yield` は組み立て時の剥がしのみに依存します。
- 親ターンゲートは構造化台帳ではなく、テキストの証跡サマリとその `FAIL` / `[stale]` マーカーに基づいて推論します。
- `aggregate_deps` は生の依存結果を連結するだけで要約しません。そのため巨大な結果はディスパッチされるタスクテキストを膨らませます。
- 子コンテキストの独立は設計上の固定事項です：親トランスクリプトを継承するモードは存在しません。
- 子の checkpoint は実行後に最新のみ保持されます：child thread は最新のトップレベル checkpoint とその writes だけを残し、`tools:*` / `model:*` 名前空間は削除されます。メインセッションの削除は全子孫 run に連鎖し、起動 sweep はルートセッションが消えた孤児サブツリーを削除します。
