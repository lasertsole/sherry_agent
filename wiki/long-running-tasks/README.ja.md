# ⏳ 長時間タスク：TaskFlow、予算、締め切り、記憶、継続性

[English](README.md) · [中文](README.zh.md) · [한국어](README.ko.md) · **日本語**

> **ストレージ(2026-11-13):** TaskFlow、todos、サブエージェントレジストリ、エビデンス台帳は `src/data/registry.db`(`task_flows` / `todos` / `subagent_runs` / `evidence_events` テーブル)を共有します。起動時の一度きりの移行が旧ストア DB をコピーし、`*.bak` に改名します。

> エージェントが単一ターンを超えて生き続ける作業をどう実行するか：永続化された SQLite DAG エンジン（`taskflow` / `taskflow` / `taskflow_inspect`、19 action を覆う 3 つのグループ化ツール）が、依存関係を持つステップを会話ターンをまたいで追跡し、各ステップを分離された子エージェントへディスパッチし、オプトインのポリシーに従って失敗/死亡ステップを再ディスパッチし、受け入れ基準を持つステップ結果を TaskFlow 決定モデル（`TASKFLOW_LLM_*`、未設定時は補助 LLM）が審査し（`pass` / `retry` / `block`）、予算に対してトークン/コスト消費を集計し、バックグラウンド sweeper が期限切れやアイドル状態の flow を失効させ、セッションごとに分離された flow ボードを公開し（すべての読み取りは SQL 層で所有セッションをフィルタし、子エージェントが taskflow/todolist/knowledge を受け取ることはありません）、2 層メモリシステム、要約と TaskFlow の橋渡し、ツール出力の一行要約、セッション間の継続性、サブエージェント完了時のメモリ還流、そしてアクティブな flow のシステムプロンプトへの自動再注入を通じて、コンテキストを先へ引き継ぎます。

一次情報：`agent/tools/taskflow/**`、`agent/tools/memory.py`、`agent/middlewares/summarization/core.py`（TaskFlow コンテキストブロック）、`agent/middlewares/subagent_completion_drain/core.py`（メモリ還流）、`agent/middlewares/task_intent/core.py`、`agent/middlewares/todo_continuation/core.py`、`context_engine/session_continuity.py`、`workspace/prompt_builder.py`、`pub/func/message/tool_output_prune.py`、`agent/tools/subagent/registry/sweeper.py`、`agent/wrapper/**`、`config/features/**`。以下の定数、シグネチャ、行番号はすべてこのコードと突き合わせて検証済みです。

## 目次

- [概要](#-概要)
- [TaskFlow エンジン](engine/README.ja.md)
  - [TaskFlow DAG エンジン](engine/README.ja.md#-taskflow-dag-エンジン)
  - [ステップ再試行ポリシー](engine/README.ja.md#-ステップ再試行ポリシー)
  - [トークン / コスト予算](engine/README.ja.md#-トークン--コスト予算)
  - [タスク締め切り](engine/README.ja.md#-タスク締め切り)
  - [結果検証](engine/README.ja.md#-結果検証)
  - [進捗レポート](engine/README.ja.md#-進捗レポート)
  - [アイドル検出](engine/README.ja.md#-アイドル検出)
  - [セッションボードと分離](engine/README.ja.md#-セッションボードと分離)
- [メモリと継続性](memory/README.ja.md)
  - [階層メモリ](memory/README.ja.md#-階層メモリ)
  - [要約 ↔ TaskFlow 連携](memory/README.ja.md#-要約--taskflow-連携)
  - [サブエージェントメモリ還流](memory/README.ja.md#-サブエージェントメモリ還流)
  - [ツール出力の要約](memory/README.ja.md#-ツール出力の要約)
  - [セッション継続性](memory/README.ja.md#-セッション継続性)
  - [TaskFlow 自動再開](memory/README.ja.md#-taskflow-自動再開)
- [判定ゲート](gates/README.ja.md)
- [エビデンス台帳](gates/evidence-ledger/README.ja.md)
- [並行レーン](lanes/README.ja.md)
- [WorkMode サブメカニズム](workmode/README.ja.md)
- [未参照フロー孤児 GC](#-未参照フロー孤児-gc)
- [ディスパッチ直列化と冪等プランニング](#-dispatch-serialization--idempotent-planning)
- [設定レジストリ](#-設定レジストリ)
- [アーキテクチャ図](#-アーキテクチャ図)
- [API リファレンス](#-api-リファレンス)
- [テスト](#-テスト)
- [既知の制限](#-既知の制限)

## 🎯 概要

長時間タスクスタックは、メインエージェントがマルチターンの作業を**永続的な flow** へ分解し、そのステップ同士が依存し合えるようにし、各準備完了ステップを子エージェントへディスパッチし、プロセス再起動を生き延びられるようにします。6 つのサブシステムが協調します：

| # | サブシステム | 入口 | 永続化先 |
| :- | :--- | :--- | :--- |
| 1 | **TaskFlow DAG エンジン** | `agent/tools/taskflow/` | `src/data/registry.db`（SQLite、WAL） |
| 2 | **トークン / コスト予算** | `taskflow(action="budget")`、`taskflow(action="resume")` | `task_flows.total_tokens` / `total_cost` / `token_budget` |
| 3 | **締め切り** | `taskflow(action="create", deadline_hours=…)` + sweeper | `task_flows.deadline_ts` |
| 4 | **アイドル検出** | sweeper `_scan_stale_waiting_taskflows` | `wait_json` の古いマーカー |
| 5 | **継続性 / 自動再開** | `context_engine/session_continuity.py`、`workspace/prompt_builder.py` | `src/data/session_continuity/*.json` + プロンプトブロック |
| 6 | **未参照フロー孤児 GC** | sweeper `_unreferenced_flow_sweep` / `_liveness_sweep` | `task_flows.updated_at` / アクティブ `todos` |

全体を貫く設計契約は**エラーをテキストとして返す**ことです：ツールは業務エラーをモデルへ投げず、`Error:` で始まる人間可読な文字列を返します。すべてのバックグラウンドフックは**フェイルオープン**です——レジストリが使えなくても sweeper がクラッシュしても、「長時間タスクのコンテキストなし」へ退化するだけで、ターンを壊すことはありません。

## ♻️ 未参照フロー孤児 GC

TaskFlow は**アクティブな todo ルート**で生存します。`taskflow(action="create")` と `taskflow(action="plan")` は作成時にフロー単位の `pending` todo を 1 行バインドし（`step_id` なし）、この todo はフローが終端になるまで完了できません。`todo` はこれを引き継ぐ必要があります。ローカルの `patch`/`add`/`remove` action を優先してください（`todo_id` と `flow_id` を保持します）。全量 `replace` は id を再発行するため、ルート todo が孤児になる可能性があります。sweeper は起動時と毎 tick に 2 つの補完的なパスを実行します：

| パス | 条件 | 動作 |
| :--- | :--- | :--- |
| 未参照マーク | todo の状態が `pending`/`in_progress` で `flow_id` を持つ | そのフローを到達可能としてマークする |
| 未参照スイープ | 非終端・未被 supersede・アクティブなルートなし、かつ `updated_at` が `unreferenced_flow_grace_seconds`（300 秒）より古い | `failed` / `orphan_unreferenced` |
| 子セッション liveness | session key が `agent:*:subagent:*` または `agent:*:swarm:*`、ライブ run なし、同じ grace 超過 | `failed` / `session_dead` |
| フロー liveness | メインセッションが `stale_action_hours`（12 時間）無活動、ライブ子なし | `failed` / `stale_swept` または `session_dead` |
| ゾンビ todo | アクティブな todo が failed/cancelled フローを参照 | todo を `cancelled` |
| prune | 終端/superseded 行が `max_total_flows_per_session`（200）超過 | 最も古い行を削除 |

ライブ子は回収を拒否します。grace は `todos` と `task_flows` テーブルの間の作成/バインド競合を覆い、セッションレベルの liveness は既に期限切れのフローのみを対象にするため、socket のない起動時に最近の作業を一括誤殺しません。各 mutation は `updated_at` を更新し、終端遷移は `terminal_reason` を記録します。superseded の前駆は `cancelled` / `superseded` になります。`taskflow(action="finish")` には 3 つの独立予算（nudge、連続失敗、プロトコル違反）があり、超過時は自動失敗して detached 子を記録し、`auto_kill_on_detach` が有効なら**kill** します——失敗した flow は結果を回収できないため、生かしておくとレーンを占有するだけです。`depends_on` の循環は作成/更新時に拒否され（深さ優先、id は先に検証済み）、フローを非活動スイープまで固定しません。`supersede` は `expected_revision` を進めるため、旧リビジョンを持つ書き手はキャンセル済みフローを復活させるのではなく CAS に失敗します。stale-WAITING マーカーは `updated_at` に触れずにペイロードを書き込みます——その列はスイープが読む非活動時計そのものだからです。`todo` の全置換は 1 トランザクションなので、ルートクエリは DELETE と INSERT の間の空窓を見ません。

全置換がルート todo を落とした場合、猶予期間を待たずに `update_todos` が孤立 flow を即座に補償する（方針: `TODOLIST_INFRA["orphan_flow_on_drop"]`）。直後にセッション限定の sweep が走り、flow が終端に達するとルート todo へ即座に通知する。稼働中 flow と似た目標の作成は `ack_dup` がない限り警告される。

出典：`agent/tools/taskflow/registry/store_sqlite.py`、`agent/tools/subagent/registry/sweeper.py`、`agent/tools/todolist/service.py`、`agent/tools/taskflow/tools/taskflow_create.py`、`agent/tools/taskflow/tools/taskflow_finish.py`, `agent/tools/taskflow/tools/_shared.py`、`config/features/agent_side/taskflow_infra.py`；テスト：`tests/agent/tools/taskflow/test_unreferenced_flow_gc.py`, `tests/agent/tools/taskflow/test_reference_integrity.py`。

## 🔒 Dispatch Serialization & Idempotent Planning

- `taskflow(action="plan")` の自動生成 id は**安定**になりました：`plan-<sha256(session_id + goal)[:10]>`。同じセッションで同じ goal を再計画すると、既存の**非終端**フローを冪等成功として返し、2 つ目を作りません。終端フローは引き続きエラーです（別 id か後継フローを使います）。`flow_id` はグローバル主キーで所有はセッション単位のため、seed に session id を含めます。作成後は**初期 ready step をすべて自動 dispatch** します（依存のない兄弟）。個々の spawn 失敗は fail-open（その step は `ready` のまま）です。表示される plan は dispatch 後の状態です。`taskflow(action="replan")` と `taskflow(action="update_steps")` も新しい ready step を同じように自動ディスパッチします（`auto_dispatch=False` で ready のまま残せます）。
- `taskflow(action="resume")` の auto-dispatch は**フロー全体**を走査します（今回 unlock した下流だけではありません）：`newly_ready ∪ all_ready` を 1 つの有界並列 wave で dispatch します。これにより、以前から ready なのに名前を挙げられていなかった兄弟ブランチも起動します。既に dispatched の step は除外され、フローロック内で再確認されるため二重 spawn はしません。
- step は `auto: false`（既定 `true`）で自動ディスパッチをオプトアウトできます：依存が満たされても plan/resume/replan/update_steps はその step をスキップし、メインエージェントの確認チェックポイントとして `READY` のままにします。`taskflow(action="wait_all")` と完了 drain のヒントはこれを `Manual dispatch checkpoint` として明示します。上流の結果を確認し（必要なら `update_steps` で task を調整し）、`taskflow(action="dispatch", step_ids=[...])` を明示的に呼び出して起動します。明示 dispatch だけが `auto: false` step を開始する経路です。
- `taskflow(action="complete_step")` は**メイン実行者の経路**です: メインエージェントが READY ステップを自分で実行した場合(例えばすべての子コマンドが拒否されるホスト)、結果を `executor="main"` として記録し、ステップの `response_schema` を先に検証し、成功時のみ依存を unlock します。dispatched のステップは拒否され(resume の担当)、CompletionJudge の判定はここでは消費されません——`failed` 判定は子への再 dispatch になるためです。フロー水準の finish ゲートはそのまま適用されます。
- TaskFlow board reminder はモデル対応が必要な作業だけを強調します：永続化された `last_spawn_error` を持つ ready step は `dispatch failed: s1(...) — retry via taskflow(action='dispatch', step_ids=['s1'])` として列挙し、通常の ready は中立的な `ready: N` カウントだけを表示します（dispatch の促しなし——自動 dispatch が起動し、`auto: false` チェックポイントは `wait_all` / 完了 drain がイベント駆動で通知します）。blocked step は件数と `block_reason` を表示し（DAG 依存が原因なら `waiting on upstream: <dep>` を付記）、`next:` ヒントにも状態が付きます。cooldown が `TASKFLOW_INFRA["taskflow_reminder_cooldown_when_ready"]`（1）に短縮されるのは、spawn 失敗または判断が必要な blocked step（`block_reason` が記録済み。上流待ちだけなら実行中の正常状態）がある間だけです。それ以外は通常の 5 ターンで、`only_if_changed` は同一 board の再注入を引き続き抑制します。
- **プランナー制約伝播とガード：** `taskflow_plan` / `taskflow_replan` は完全な元タスクの明示的ハード制約（`---` ハーネスラッパー末尾を含む。`read_current_user_task` は 16k 上限でも制約を残すため有界な先頭+末尾を保持）をプランナー/replan prompt と各子タスクの `## Hard constraints (authoritative)` ブロックへ渡します。解析後は両経路が `reduce_transitive_deps()` を呼び、冗長な推移的 `depends_on` だけを除去（真のダイヤモンドは保持）するため、`step-3 depends_on=[step-1, step-2]` は `[step-2]` になり同じチェーンに残ります。`validate_plan_against_constraints()` はハード制約で禁止された commit/テスト書き込みステップ、独立分岐間で重複する `allowed_paths`、単一ファイルの過剰分割を拒否し、違反時は 1 回だけ修正リトライし、なお違反ならフローを作成/更新せずエラー返却します（`taskflow_plan` の既定 `max_steps=8` とプロンプト規則は変更なし）。
- `taskflow(action="create")` は重複した**非終端** `flow_id` を冪等成功（revision + status）として返します。終端フロー、または他セッション所有の id はエラーのままです。
- 手動 `taskflow(action="dispatch")` と plan/resume/replan/update_steps の auto-dispatch wave は `_dispatch.flow_dispatch_lock(flow_id)` を共有します：read → validate → spawn → persist の全体をフロー単位で直列化し、wave はロック取得後に各 step がまだ `ready` か再確認します。ロックは**プロセス内**です（単一バックエンド、TaskFlow は main-only）。マルチプロセス配置では DB lease が必要です。
- **線形チェーン・セッション再利用**（常時有効。`chain_max_steps`=4、`chain_max_tokens`=5000000）：`taskflow(action="plan")` / `update_steps` / `replan` 時に、直列 DAG 区間（入度 > 1、出度 > 1、またはステップ上限で分割）へ `chain_id` / `chain_position`（`head` / `intermediate` / `tail`）を付与します。チェーンごとに 1 つの子セッションを `chain_session_keys` に保存し、後続 step は `continue_subagent_session` で同じセッションに新しい run（新しい `run_id` / generation、同じ checkpoint）を開始します。分岐した子は `skip_inherited_marks` + `fork_from_session_key` で親 checkpoint をフォークし（継承メッセージが `min(int(window * 0.60), window - 2 * max_output)` トークンに達すると、dispatch が fork 専用の圧縮スナップショットを 1 つ生成して先行セッション単位のプロセス内有界 LRU にキャッシュします。兄弟分岐はそれを再利用し、先行 checkpoint / コンテキストは書き換えず、失敗時は生の fork メッセージへフェイルオープンします）、合流ノードは新規 spawn、`chain_max_tokens` を超えた step は新しいセッションへロールオーバーします（`chain_retired_session_keys`）。auto-resume と結果の冪等性は `(flow_id, step_id)` でルーティングし、`find_runs_by_child_session_key` は generation 順の履歴を返します。証拠レコーダーは `step_id` を書き込み、`verify_step_evidence` は run-id turn スコープで各 run のツール呼び出しを分離します。クリーンアップはチェーン終端（かつ分岐子の dispatch 完了）まで checkpoint を保持し、その後 `prune_session_checkpoints` で整理します。judge/schema の再試行は同じセッションを継続し、timeout/crash の置換は新しいセッションを割り当てます。
- **mutating 重複計測（2026-10-22）：** 225 checkpoint スレッド、204 ツール呼び出し——122 `ast_grep_search`、34 `terminal`、23 `execute_code`、10 `explore`、5 `ast_grep_rewrite`、5 `question`、3 `write_file`、1 `python_repl`、1 `sessions_spawn`——連続する同名 + 同引数の成功 mutating 呼び出しは**0 件**でした。そのため `ToolCallSignature` ミドルウェアは追加せず、`ToolGuardrails` が引き続きループ検出を担当します。実際の繰り返しがテレメトリで確認された場合のみ mutating カウンタを再検討します。

出典：`agent/tools/taskflow/tools/_dispatch.py`、`agent/tools/taskflow/tools/taskflow_plan.py`、`agent/tools/taskflow/tools/taskflow_create.py`、`agent/tools/taskflow/tools/taskflow_dispatch.py`、`agent/tools/taskflow/tools/taskflow_resume.py`、`workspace/prompt_builder.py`、`agent/middlewares/reminder_catalog/`；テスト：`tests/agent/tools/taskflow/test_no_double_dispatch.py`、`tests/agent/tools/taskflow/test_plan_replan_loop.py`、`tests/agent/tools/taskflow/test_concurrent_dispatch.py`、`tests/agent/tools/taskflow/test_taskflow_plan_auto_dispatch.py`、`tests/agent/tools/taskflow/test_taskflow_resume_all_ready.py`、`tests/agent/middlewares/test_taskflow_reminder_ready.py`。

## 🧩 役割別モデルと異種 judge

- `SUBAGENT_LLM_*` は 2 つの機能モード（`executor` / `explore`）が共有する唯一のモデルファミリです。設定したファミリ（provider か api_base、または `MODEL_LOCAL=true` で MAIN モデルのローカル GGUF を再利用）はすべての子に適用され、**空**ならロール定義のティア（`model_tier: auxiliary`）を維持します。旧ロール別キー（`EXECUTOR_LLM_*` / `RESEARCHER_LLM_*` / `LIBRARIAN_LLM_*` / `EXPLORE_LLM_*`）は移行フォールバックのみです。
- 子エージェントのモデル選択順は、セッション モデル profile → 名前付き model override → **設定済み**の `SUBAGENT_LLM_*` ファミリ → 役割のモデルティア → depth ロールです。出力上限の解決と永続化される構造化出力の劣化キーもこの順序を反映し、spawn ログと 1 件の `subagent_model` trajectory イベントが実際のモデルと取得元（`role_profile` / `model_override` / `role_family` / `tier_*` / `depth_*`）を記録します。
- `GET /sherry-config/model-roles` は各 judge/役割の `{family, configured, local, source, effective_provider, effective_model, max_output_tokens}` を返します。モデル設定タブは単一のサブエージェント モデルファミリを通常のモデル profile カードとして表示し（接続テストも可）、「役割の既定ティアを維持」バッジと有効モデル行を出します。
- 異種 judge：CompletionJudge は `AUXILIARY_LLM_*`（CJ_LLM ファミリはありません）、オプトインの 1〜10 自評価は `TASKFLOW_LLM_*`（未設定なら補助）、実行者は `SUBAGENT_LLM_*` ファミリまたはティアです。judge を実行者と別ファミリにすると同源の盲点（同じモデルが同じ入力で同じように誤る）を減らせます。強制はなく、空設定なら継承関係は従来どおりです。

## ⚙️ 設定レジストリ

すべての調整値は `config/features/` 配下にあり、これは**オブジェクト単位 `TypedDict` パッケージ**です——単一の巨大モジュールではありません。3 つの部分に分かれます：

| 部分 | 内容 |
| :--- | :--- |
| `config/features/agent_side/` | **62** 個のエージェント側設定モジュール（ミドルウェア、ツール、LLM クライアント、メモリ、TaskFlow、ツール並列安全） |
| `config/features/infra_side/` | **33** 個のインフラ側設定モジュール（サーバー、ログイン、キュー、スキル、コンテキストエンジン、ランタイム、ウェブ検索、モデル価格、ローカルモデルのダウンロード、ローカルモデル daemon、ログ保持、WS レート制限） |
| `config/features/_env.py` | 唯一の共有環境ヘルパー |

各モジュールは `class XxxConfig(TypedDict)` とモジュールレベルの定数 `XXX: XxxConfig = {…}` を定義します。環境対応モジュールはビルダー `def _build_xxx(env: Mapping[str, str] | None = None) -> XxxConfig` を定義し、`env or os.environ` を読んでインポート時に定数を具体化します。環境ヘルパーは `_env_int(name, default, env)`（`config/features/_env.py:9`）で、`1/true/yes/on` と `0/false/no/off/""` を受け付け、決して例外を投げません。

レジストリは現在 **95 個の feature オブジェクトを保持します——エージェント側 62 + インフラ側 33——各パッケージの `__init__.py` を通じて再エクスポートされ、`config/features/__init__.py` が集約するため、消費側は片方の半分またはレジストリ全体を 1 か所からインポートできます。消費側コードは定数をインポートして直接インデックスします（例：`ITERATION_BUDGET["default_max_iterations"]`）。`get_feature`/`load_feature` アクセサは存在しません。`config/__init__.py:38-39` は `GATEWAY` から `API_HOST`/`API_PORT` を導出します。

本文書に最も関係する定数：

| 設定オブジェクト | フィールド | 値 |
| :--- | :--- | :--- |
| `TASKFLOW_INFRA`（`agent_side/taskflow_infra.py`） | `busy_timeout_ms` | 5000 |
| | `init_wait_timeout_s` | 10.0 |
| | `persist_max_attempts` | 3 |
| | `wait_all_min_poll_interval_seconds` | 0.05 |
| | `wait_all_default_timeout_seconds` | 300.0（非推奨フォールバック；wait_all 既定 0 = DAG クリティカルパス） |
| | `wait_all_default_poll_interval_seconds` | 0.5 |
| | `waiting_timeout_hours` | 24 |
| | `max_steps_per_flow` | 20 |
| | `max_flows_per_session` | 20 |
| `MODEL_PRICING`（`infra_side/model_pricing.py`） | `model_pricing_per_m_tokens` | `glm-5` / `deepseek-chat` / `kimi-latest` / `_default` |
| | `budget_warn_threshold` | 0.80 |
| `SUMMARIZATION`（`agent_side/summarization.py`） | `prune_protect_tokens` | 40000 |
| | `prune_min_reduction_tokens` | 5000 |
| | `protected_tools` | `{"memory", "skill_view", "skill_list"}` |
| `MES_MEMORY`（`infra_side/mes_memory.py`） | `busy_timeout_s` / `connect_attempts` | 10.0 / 5 |

## 🏗️ アーキテクチャ図

```
                    ┌────────────────────────────────────────────────────────┐
                    │              agent/wrapper/ registry                   │
                    │  apply_graph_wrappers() → innermost-first chain:       │
                    │  RepetitionGuardWrapper → ContextLimitGuardWrapper     │
                    └───────────────────────────┬────────────────────────────┘
                                                │ wraps the compiled graph
                          ┌─────────────────────▼────────────────────────┐
                          │                MAIN AGENT                     │
                          │  create_agent + middleware chain             │
                          └───────────────┬──────────────────────────────┘
                                          │
        ┌─────────────────────────────────┼─────────────────────────────────────────┐
        ▼                                 ▼                                         ▼
┌───────────────────┐          ┌──────────────────────┐                 ┌────────────────────────┐
│ taskflow_* tools  │          │  memory tool         │                 │ prompt_builder         │
│ (14, main_only)   │          │  add/replace/remove  │                 │ build_system_prompt    │
└────────┬──────────┘          └──────────┬───────────┘                 └───────────┬────────────┘
         │                                │                                         │
         ▼                                ▼                                         ▼
┌───────────────────┐          ┌──────────────────────┐                 ┌────────────────────────┐
│ TaskFlow store    │          │ MemoryStore (L1)     │                 │ ─ MEMORY/USER snapshot │
│ task_flows (WAL)  │          │  agent/tools/        │                 │ ─ Pending TaskFlows    │
│ state_json DAG    │          │  memory.py           │                 │ ─ Last Session         │
│ + retry/validation│          │                      │                 │                        │
└────────┬──────────┘          └──────────────────────┘                 └────────────────────────┘
         │ dispatch_child()                                                       ▲
         ▼                                                                        │ continuity json
┌───────────────────┐     announce/settle     ┌────────────────────────┐           │
│ child subagent    │ ──────────────────────▶ │ taskflow(action="resume")        │           │
│ sessions          │                         │ (+ token_usage budget) │           │
└───────────────────┘                         └───────────┬────────────┘           │
         │                                                │                        │
         │ drain                                          │                        │
         ▼                                                │                        │
┌──────────────────────────────┐                          │                        │
│ SubagentCompletionDrain      │                          │                        │
│ _backflow_shared_memory      │                          │                        │
└──────────────────────────────┘                          │                        │
         ┌────────────────────────────────────────────────┘                        │
         ▼                                                                         │
┌──────────────────────────────┐    every sweep    ┌───────────────────────────┐   │
│ SUBAGENT SWEEPER             │◀─────────────────▶│ Summarization middleware  │   │
│ _expire_overdue_taskflows    │                   │ prune → summary           │   │
│ _scan_stale_waiting_taskflows│                   │ (+TaskFlow)               │   │
└──────────────────────────────┘                   │                           │   │
                                                   └───────────┬───────────────┘   │
                                                               │ clear_session      │
                                                               ▼                    │
                                                   ┌───────────────────────────┐    │
                                                   │ session_continuity JSON   │────┘
                                                   └───────────────────────────┘
```

コンパイル済みグラフは **`agent/wrapper/`** パッケージがラップし、同パッケージがガードを所有します。`agent.wrapper.registry` はプロセス全体の、順序付きでプラグ可能なチェーン（`register_graph_wrapper`、`unregister_graph_wrapper`、`apply_graph_wrappers`、`reset_graph_wrappers`）を公開し、`GraphWrapperFactory` エントリは**最内優先**で適用されます；既定エントリは `RepetitionGuardWrapper(phantom_stream_guard=True)`、次に `ContextLimitGuardWrapper(context_window=main_llm_max_tokens)` です。ストリーム重複ガードは `agent/wrapper/repetition_guard.py`、コンテキストウィンドウガードは `agent/wrapper/context_limit.py` にあります。**メモリ還流**は `agent/middlewares/subagent_completion_drain/core.py` の `SubagentCompletionDrainMiddleware` が実行します。

## 📚 API リファレンス

### TaskFlow ツール

| ツール | シグネチャ | 戻り値 |
| :--- | :--- | :--- |
| `taskflow(action="create")` | `(flow_id, description="", initial_state=None, session_id, deadline_hours=None)` | 作成した id/ステータス/リビジョン（+ 締め切り） |
| `taskflow(action="run_task")` | `(flow_id, task, label=None, expected_revision=None, depends_on=None, validation_criteria=None, retry_policy=None, session_id)` | ディスパッチ済みステップ、または未充足依存付き `blocked` |
| `taskflow(action="dispatch")` | `(flow_id, step_ids, expected_revision=None, session_id)` | ディスパッチ済み step id + リビジョン |
| `taskflow(action="wait_all")` | `(flow_id, poll_interval_seconds=0.5, session_id)` | flow 全体の待機レポート（クリティカルパスから自動計算；自動ディスパッチ波と再試行置換を追跡；完了・停止・タイムアウト時の部分レポート）
| `taskflow(action="resume")` | `(flow_id, child_session_key="", result="", expected_revision=None, token_usage=None, validation_criteria=None, auto_dispatch=True, session_id)` | 再開後ステータス、アンロック id、全 ready step の自動 dispatch（下流 + 兄弟）、ステップ状態カウント、基準エコー、判定器の判定、再試行ノート |
| `taskflow(action="complete_step")` | `(flow_id, step_id, result, step_outcome="success", structured_result=None, expected_revision=None, session_id)` | ステップの新状態、unlock された id、状態カウント。`response_schema` を先に検証し、`executor=main` を記録 |
| `taskflow(action="set_waiting")` | `(flow_id, wait_reason="", expected_revision=None, session_id)` | waiting ステータス + リビジョン |
| `taskflow_inspect(action="summary")` | `(flow_id, session_id)` | 待機/締め切り状態を含む完全な flow 状態 |
| `taskflow_inspect(action="progress")` | `(flow_id, session_id)` | 完了率、内訳、実行中ステップ、次のステップ、残り推定 |
| `taskflow(action="budget")` | `(flow_id, action="query", token_budget=None, expected_revision=None, session_id)` | 予算レポート、または設定確認 |
| `taskflow_inspect(action="list")` | `(status_filter="active", session_id)` | このセッションのボード（`active` / `all` / ステータス名） |
| `taskflow(action="finish")` | `(flow_id, summary="", expected_revision=None, session_id)` | 終端 `done`（4 ゲート；evidence_reconciliation の Phase 1 台帳読み取りは不可読なら `evidence_unavailable` でハード拒否、リプレイと Phase 2 フォークはフェイルオープン） |
| `taskflow(action="replan")` | `(flow_id, reason="", blocked_step_id=None, keep_done=True, auto_dispatch=True, session_id)` | 目標 + 完了済み結果 + 失敗理由から**未完了**ステップを再生成（完了/実行中は保持、変更ステップの下流は blocked に戻る、新しい ready ステップは `auto_dispatch=false` または step の `auto: false` を除き自動ディスパッチ、1 フロー ≤ 3 回） |
| `taskflow(action="update_steps")` | `(flow_id, steps, expected_revision=None, auto_dispatch=True, session_id)` | ステップリストの完全置換；依存が満たされた ready ステップは `auto_dispatch=false` または step の `auto: false` を除き自動ディスパッチ |
| `taskflow(action="plan")` | `(goal, flow_id="", context=None, max_steps=8, session_id)` | 目標を依存順の新フローに分解。初期 ready の兄弟 step は自動ディスパッチ（`auto: false` の step を除く） |
| `taskflow(action="fail")` | `(flow_id, reason="", expected_revision=None, session_id)` | 終端 `failed` |
| `taskflow(action="cancel")` | `(flow_id, reason="", expected_revision=None, session_id, rollback_files=True)` | 終端 `cancelled`。未完了の step はすべて `cancelled` になり（done は保持）、既定で flow 中のファイル変更を開始チェックポイントへロールバックします（flow evidence があれば precise、なければ shadow ウィンドウ全体）。`rollback_files=false` でファイル保持。dispatched の子は kill されないため、実行中の子がいれば `false` 推奨（または先に kill/待機） |

### memory ツールのアクション

| アクション | シグネチャ | 戻り値 |
| :--- | :--- | :--- |
| `add` / `replace` / `remove` | `memory(action, target="memory"\|"user", content, old_text)` | JSON 成功/エラー |

### 主要な関数と定数

| シンボル | 場所 | 役割 |
| :--- | :--- | :--- |
| `TaskFlowStatus` / `StepStatus` | `agent/tools/taskflow/config.py:11,21` | ライフサイクル / DAG 列挙 |
| `update_flow` | `agent/tools/taskflow/registry/store_sqlite.py` | 楽観的ロック付きセッションスコープ変更 |
| `get_active_flows_sync` | `agent/tools/taskflow/registry/store_sqlite.py` | セッションスコープのアクティブ flow 読み取り（SQL `session_id` フィルタ） |
| `get_overdue_flows` / `get_waiting_flows` | `store_sqlite.py` | sweeper クエリ（意図的にセッション横断） |
| `deps_satisfied` / `unlock_dependents` | `agent/tools/taskflow/tools/_shared.py:115,153` | DAG 遷移 |
| `update_flow_with_conflict_retry` | `_shared.py:191` | 生成済みの子を失わない永続化 |
| `_expire_overdue_taskflows` | `agent/tools/subagent/registry/sweeper.py:123` | 締め切りの執行 |
| `_scan_stale_waiting_taskflows` | `sweeper.py:154` | アイドル検出マーカー |
| `_get_taskflow_context_sync` | `agent/middlewares/summarization/core.py:122` | 要約連携 |
| `_build_taskflow_block` | `workspace/prompt_builder.py:145` | 自動再開プロンプトブロック |
| `prune_tool_outputs` | `pub/func/message/tool_output_prune.py:104` | ツール出力の一行要約 |
| `auto_save_on_session_end` | `context_engine/session_continuity.py:117` | 継続性保存フック |
| `append_entries` | `agent/tools/memory.py` | `memory` / `user` ターゲットへの一括追記（facts は超過時に使用状況で淘汰） |
| `get_all_flows_sync` | `agent/tools/taskflow/registry/store_sqlite.py` | セッションボード読み取り（SQL `session_id` フィルタ） |
| `classify_failure` / `should_retry_failure` | `agent/tools/taskflow/tools/_retry.py:56,103` | 失敗分類 |
| `plan_settled_retries` / `persist_retry_actions` | `agent/tools/taskflow/tools/_retry.py:218,273` | wait_all 再試行の計画/永続化 |
| `_backflow_shared_memory` | `agent/middlewares/subagent_completion_drain/core.py:93` | メモリ還流の照合 |
| `judge_completion` | `agent/tools/subagent/spawn/completion_judge.py` | 統一サブエージェント完了ゲート（決定的事実確認 + 補助 LLM `done` / `continue`） |
| `collect_evidence_summary` | `agent/tools/taskflow/evidence_collector.py:22` | 判定プロンプト用 evidence 要約 |
| `apply_graph_wrappers` | `agent/wrapper/registry.py:69` | プラグ可能なグラフラッパーチェーン |

### step への skill 紐付け（`skills`）

step は `skills: ["browser", "code-wiki"]` を宣言できます。dispatch 時に、システムは各スキルの SKILL.md を——cron と同じ `[IMPORTANT: The user has invoked the "X" skill…]` ヘッダで包んで——task テキストの前に前置します。これにより**子エージェント**がスキルの指示を直接受け取り、オーケストレーターは中継のためだけに自分のコンテキストで `skill_view` する必要がなくなります（LLM による言い換えも挟みません）。順序はスキル → step の task → `## Upstream Results` → 入力パラメータ → judge フィードバック。読み込めなくなったバインディング（スキルが削除・改名）はログしてスキップし、step はそのまま dispatch されます（fail-open）。前置処理は共有の task テキストビルダー内にあるため、すべての dispatch 経路（dispatch / run_task / resume / auto-dispatch / retry）が持ちます。`taskflow(action="plan")` のプランナーがこのフィールドを出力でき、`taskflow(action="update_steps")` で既存 step に追加・変更できます。読み込むと使用テレメトリが +1 され（curator はそのスキルを active と見なします）、組み立てたプロンプトは cron と同じ警告のみのインジェクション走査を受けます。

### 合成集約（`aggregate_deps`）

`taskflow(action="run_task", aggregate_deps=true)` は、依存結果を `## Upstream Results` ブロックとしてディスパッチされるタスクへ追記する合成ステップを指定します。`build_task_with_dep_results(step, steps, results)` は `depends_on` 順に各依存の `child_session_key` を flow の `{child_session_key, result, result_hash}` レコードに照合し、結果が無ければ `no result recorded` プレースホルダへフォールバックします。集約は再ディスパッチのたびに安定した結果から再導出されるため、保存済みステップタスクは決して書き換えられません。フラグを省略すれば従来のディスパッチ本文は不変です。**join ステップ**（`depends_on` が 2 件以上）は `TASKFLOW_INFRA["join_handoff_enabled"]` が有効（既定で有効）な場合、`"aggregate_deps": false` を明示しない限りこの handoff が自動的に追記されます。注入されるブロックには上限があります：依存ごとに `aggregate_result_per_dep_max_chars`（4000）文字、ブロック全体で `aggregate_result_total_max_chars`（16000）文字までで、`depends_on` 順の water-filling で配分します。超過分は head+tail で切り詰め、どれだけ落としたかを可視マーカーで示します（受け取り手はサブエージェントで、flow の results を自分では読めません）。上限内に収まる結果は従来のテキストとバイト単位で同一です。

## 🧪 テスト

TaskFlow スイートは `tests/agent/tools/taskflow/` にあります（48 個の `unit` テストファイル + 共有 `conftest.py`）：

| テストファイル | カバー内容 |
| :--- | :--- |
| `test_store_sqlite.py` | CRUD、リビジョン増分、楽観的並行性競合、WAL、同期アクセサ、active/waiting/terminal フィルタ |
| `test_step_graph.py` | `deps_satisfied`、`mark_step_done`、`unlock_dependents`、旧ステータス導出、自己依存ガード |
| `test_summary_dag.py` | `taskflow_inspect(action="summary")` の DAG 描画 |
| `test_resume_dag.py` | 再開で done 化、後続アンロック、部分完了、冪等な空操作 |
| `test_taskflow_resume_all_ready.py` | resume がフロー全体を走査：unlock された下流 + ready の兄弟、オプトアウト、二重 spawn なし、部分失敗 |
| `test_taskflow_plan_auto_dispatch.py` | plan が初期 ready 集合を自動 dispatch、依存 step は blocked のまま、オプトアウト、fail-open、finish dag_completeness のフォールバック |
| `tests/agent/middlewares/test_taskflow_reminder_ready.py` | spawn 失敗/blocked attention とクールダウン、呼び出し可能クールダウン、ready 判定 |
| `test_taskflow_tools.py` | 再起動を跨ぐ create→run→resume→finish、競合、終端遷移 |
| `test_taskflow_dispatch.py` | 一括ディスパッチ、オール・オア・ナッシング検証、バッチ途中失敗の永続化 |
| `test_dag_e2e.py` | プロセス再起動を跨ぐ完全並列 DAG flow |
| `test_conflict_persistence.py` | 競合後の生成済み子の永続化、再試行枯渇 |
| `test_taskflow_wait_all.py` | 自動ディスパッチ波をまたぐ flow 全体待機、タイムアウト部分レポート、無関係な生存子 |
| `test_run_task_dag.py` | ブロック登録、充足後ディスパッチ、未知依存エラー |
| `test_taskflow_progress.py` | 完了率/内訳/次のステップ/残り推定/waiting |
| `test_token_budget.py` | トークン集計、コスト計算、予算照会/設定/警告/超過 |
| `test_deadline.py` | `deadline_hours`、要約描画、sweeper 失効 |
| `test_idle_detection.py` | active/stale 待機状態、sweeper マーカー、生存子スキップ |
| `test_retry_policy.py` | ポリシー検証、失敗分類、再ディスパッチ、枯渇 |
| `test_validation.py` | 基準の保存、判定器の判定（`done`/`failed`）、上書き、フェイルオープン |
| `test_completion_judge.py` | CompletionJudge 応答解析、硬矛盾 FAILED、`done` へのフェイルオープン、プロンプト組立 |
| `test_resume_with_judge.py` | `taskflow(action="resume")` + 判定器：done/failed、再試行フィードバック注入、予算枯渇、on_judge_error |
| `test_evidence_collector.py` | 判定プロンプト用 evidence 要約の描画；staleness は後続の `stale` 行から導出 |
| `test_finish_gate.py` | 完了ゲート dag_completeness / unresolved_steps / evidence_reconciliation：DAG 完全性、blocked ステップ、失敗/stale evidence |
| `test_chain_smoke.py` | 判定器 → 再試行フィードバック → goal loop → 完了ゲートの統合スモーク（stub 補助 LLM） |
| `test_taskflow_list.py` | セッションボード描画、ステータスフィルタ、最終活動タイムスタンプ |
| `test_index_audit.py` | SQLite インデックス更新パスとクエリプラン監査 |
| `test_update_steps.py` | ステップリスト全置換：追加/削除/書き換え/並べ替えと dispatched/done 安全規則 |

横断スイート：`tests/agent/middlewares/test_lt5_memory_backflow.py`（完了排出時のメモリ照合）、`tests/agent/middlewares/test_subagent_completion_drain_reminder.py`（完了キャリア検証ゲート）、`tests/agent/middlewares/test_completion_drain_gate.py`（無条件のプログラムゲート）、`tests/agent/tools/subagent/test_completion_judge.py` + `test_goal_loop.py`（完了判定器と有界 goal loop）、`tests/agent/tools/test_evidence_auto_record.py` + `test_evidence_stale.py` + `tests/agent/tools/pub_base/test_evidence_ledger.py`（evidence 記録、stale イベント、台帳ビュー）、`tests/context_engine/test_session_continuity.py`（継続性の保存/プロンプト）、`tests/agent/middlewares/test_plan_continuation.py`（ターン終了時の継続）、`tests/pub/func/message/test_tool_output_prune.py`（一行要約）、`tests/workspace/test_prompt_builder_taskflow.py`（保留フローのプロンプト注入）、`tests/server/test_session_project.py`（プロジェクトディレクトリ束縛：保留/昇格、起動時のウォームアップ）、`tests/server/test_project_files.py` + `tests/agent/tools/test_session_project_root.py`（ファイルブラウザの `resolve_within` ゲートをツール境界で再実行）。

標準の uv/pytest ツールでこの領域だけを実行：

```bash
uv run pytest tests/agent/tools/taskflow -q
uv run pytest tests/context_engine/test_session_continuity.py -q
uv run pytest tests/pub/func/message/test_tool_output_prune.py -q
```

完全なプロセス分離スイートには `uv run python tests/run_tests_split.py` を使います（Group A が `unit` ファイル、Group B が `module`/`integration` ファイルを実行）。

## ⚠️ 既知の制限

- **`done` だけでは成功を意味しません。** ステップの `done` は「結果が注入され、そのステップに設定された品質ゲートをすべて通過した」ことを意味します。期待が何も設定されていない場合（`response_schema`、`judge_criteria`/`validation_criteria`、`retry_policy`）は「結果が注入された」に退化するため、エラーを報告した子でも `done` になり後続をアンロックし得ます。期待を宣言するか `step_outcome="failure"` を宣言すれば、閉ループがそれを捕まえます——`failed` / `skipped` / `cancelled` は実際のステップ状態となり、失敗は依存側をアンロックせず、`taskflow(action="finish")` も未解決ステップを残したまま完了しません。
- **`taskflow(action="wait_all")` は設計上 flow 全体スコープです。** 指定 flow にディスパッチ済みステップが残らなくなるまで（自動ディスパッチ波と再試行置換を追跡）、終端になるまで、またはタイムアウトまで待ちます。ポーリング対象は依然としてその flow の子セッションだけで、未知/クリーンアップ済みの run は確定とみなします。「すべてのアクティブ flow を待つ」グローバルプリミティブはありません。
- **アイドル検出は助言的。** sweeper は `stale_detected_at` / `stale_child_session_key` を `wait_json` に刻みますが、古い `waiting` flow を自動で失敗させることはありません。人間かモデルがマーカーに基づいて行動する必要があります。
- **継続性はチャネル依存。** `build_continuity_prompt` は channel id と chat id の両方を必要とするため、チャネルバインディングのないセッションは継続性ブロックを受け取りません。ストレージはディスク上のキー別 JSON であり、データベースではありません。
- **アクティブ flow スキャンが 3 重複。** `prompt_builder._build_taskflow_block`、`summarization._get_taskflow_context_sync`、`session_continuity._get_active_taskflow_ids_sync` が同じクエリを独立実装しています；同期を保つ必要があります。
- **レジストリ規模は 95。** 設定レジストリは 95 個の feature オブジェクト（エージェント側 62 + インフラ側 33）を保持します；インフラ側の契約テストはそのうち 21 個（GATEWAY + 20 のデータ駆動ケース）をカバーし、`DESKTOP_AGENT`、`MODEL_PRICING`、`HTTP_CLIENT`、`FILE_BROWSER`、`TRAJECTORY`、`SESSION_DIRS`、`WEB_SEARCH_CONFIG`、`MODEL_DOWNLOADS`、`LOCAL_DAEMONS`、`LOGS`、`WS_RATE_LIMIT`、`WASM_PLUGINS` を省いています（既定値は専用のテストまたは各 feature のテストスイートがカバーします）。
- **パッケージ再エクスポートの欠落。** `agent/tools/taskflow/__init__.py` は 11 個の名前しか再エクスポートしません；`taskflow(action="dispatch")` と `taskflow(action="wait_all")` は `build_taskflow_tools()` 経由で到達できますが、パッケージ `__all__` から漏れています。
- **TaskFlow ブロックは LLM プロンプト専用。** LLM 失敗時に使われる決定論的フォールバック要約は `## Current TaskFlow State` を含みません。
- **トークン会計は呼び出し側提供。** コストは `taskflow(action="resume")` が `token_usage` 辞書を受け取ったときだけ計算されます；無しで注入されたステップはゼロトークン・ゼロコストに貢献します。
- **基準がある場合の結果検証は判定器が行う。** 基準を持つステップは再開時に TaskFlow 決定モデルのステップ判定器（`TASKFLOW_LLM_*`、未設定時は補助 LLM）が審査します：`retry` はステップ自身の再試行予算内で再ディスパッチし、`block`（または予算枯渇）はステップを `blocked` にします。判定器はフェイルオープンなので、モデルエラーや解析不能な応答は `pass` に劣化します——結果が基準を満たしたという硬い保証はなく、ステップ受け入れ前のベストエフォート判定にすぎません。
- **再試行分類はテキストベース。** `classify_failure` は結果テキストに対する部分文字列ヒューリスティックです：パターン表の外の言い回しの失敗（または否定フレーズに隠れた真の失敗）は再試行を引き起こさず、空の `retry_on` は分類されたすべての失敗を再試行します。`taskflow(action="wait_all")` は結果テキストの無い死亡した子を分類できないため、予算が残る限り常に再試行予算を消費します。
- **`taskflow_inspect(action="list")` はセッションスコープ。** グローバルなセッション横断ボードは存在しません：すべての読み取りが所有 `session_id` で SQL フィルタされるため、あるセッションが別のセッションの flow を列挙することはできません。分離前の行（`session_id = ''`）はセッション読み取りからは見えませんが、sweeper のセッション横断締め切り/アイドルスキャンは解決します。
- **Knowledge の保存は計画名ではなく計画アイデンティティをキーとします。** アクセスは所有権チェック（`ownership.is_plan_associated()`：セッションの `plan_ref`、todo の `plan_ref`、または `session_ids` に当該セッションを含む boulder work）で制御され、保存ディレクトリは正規化された計画パスから導出されます——`workspace/knowledge/plans/<plan_key>/`、`plan_key = sha1(リポジトリルート相対パス)[:12]`、各ディレクトリの `meta.json` に可読な `plan_name` / `plan_ref` を記録します。**計画ファイルが異なる**同名計画は 2 セッション間で**物理的に隔離**され（各自の key ディレクトリへ書き込み）、boulder `session_ids` で**1 つの計画ファイル**を協業するセッションは同じパスに解決され 1 つのディレクトリを共有します。計画ファイルが解決できないセッションはフォールバックアイデンティティ `session-<sha1(session_id)[:8]>` に書き込みます（全 id ハッシュにより先頭 8 文字が同じセッション id も衝突しません）。レガシーの名前キー・ディレクトリは読み取り可能なまま；書き込みは常に key ディレクトリへ。`clear_session` はセッション私有のアイデンティティディレクトリを削除し、他セッションと共有された計画は保持します。サブエージェント境界は絶対的のままです——`knowledge` は `main_only` です。 サブエージェントのハンドオフはこのストアへ決定的に流れます: 各子 run は 5 フィールドのハンドオフ（`run.completion.handoff`）を保持し、plan 抽出は**現在の** plan スナップショットで run をフィルタし（cancelled/superseded の枝を除外、`resolved_position` で再マップ）、層ごとの木を深さ優先で平坦化して抽出 LLM の**前**に `handoff-tree.json` を書きます（LLM が中断しても生データは残る）。task/plan 知識には `hard_constraints` / `failed_branches_tree` / `success_steps`（plan 層は `aggregate_success_steps`）が加わり、子の `SummaryDoc` は深さ連動予算で `failed_branches` / `success_steps` を圧縮越しに保持します。
