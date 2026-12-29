# TaskFlow — DAG 依存関係を持つ永続的マルチステップタスクフロー



[English](README.md) · [中文](README.zh.md) · [한국어](README.ko.md) · **日本語**



> TaskFlow は、SQLite（楽観的ロック、WAL モード）に基づくターン間永続タスクフロー管理システムです。主な機能：分離されたサブエージェントステップのディスパッチ、DAG ベースの依存関係管理、バッチ並列ディスパッチ、フロー全体の有界待機、べき等結果注入。3 つのグループ化ツールが 16 action の完全なライフサイクル API を構成し、openclaw managedFlows インターフェースと対応します：`taskflow(action="create")` → `taskflow(action="run_task")` → `taskflow(action="dispatch")` / `taskflow(action="wait_all")` → `taskflow(action="resume")` → `taskflow(action="finish")` / `taskflow(action="fail")` / `taskflow(action="cancel")`、加えて `taskflow_inspect(action="summary")`（読み取り専用再読み）、`taskflow(action="set_waiting")`（待機状態への移行）、`taskflow_inspect(action="progress")`（進捗レポート）、`taskflow(action="budget")`（トークン/コスト予算）、`taskflow(action="update_steps")`（ステップリストの完全置換）、`taskflow_inspect(action="list")`（セッションボード）。



信頼できる情報源：`agent/tools/taskflow/tools/*.py`、`agent/tools/taskflow/registry/store_sqlite.py`、`agent/tools/taskflow/config.py`。ツール schema が実務上のリファレンスです。`taskflow` スキルは 2026-12-02 に廃止されました。



---



## 目次



- [概要](#概要)

- [アーキテクチャ](#アーキテクチャ)

- [状態機械](#状態機械)

- [ツールファミリー（3 個のツール）](#ツールファミリー3-個のツール)

- [楽観的ロックと競合リトライ](#楽観的ロックと競合リトライ)

- [DAG 依存関係システム](#dag-依存関係システム)

- [並列ステップ実行](#並列ステップ実行)

- [べき等リジューム](#べき等リジューム)

- [生成済み子エージェントを伴う競合リトライ](#生成済み子エージェントを伴う競合リトライ)

- [フロー系譜](#フロー系譜)

- [永続化と接続ライフサイクル](#永続化と接続ライフサイクル)

- [既知の制限](#既知の制限)



---



## 概要



TaskFlow（`agent/tools/taskflow/`）は、SQLite（WAL モード）上に構築された永続的タスクフローシステムで、複数の会話ターンにまたがるマルチステップ作業を管理します。各フローはライフサイクル（running → waiting → done/failed/cancelled）を持ち、ステップは互いに依存関係を宣言でき、結果は分離された子エージェントセッションから注入されます。



主要な設計方針：



- **楽観的ロック**：全変更操作は `expected_revision` を 1 ずつ増分。リビジョン競合により同時書き込みを検出（最後の書き込み優先ではない）。

- **state_json 内の DAG**：ステップ依存関係（`depends_on`）、ステータス、結果はすべてフローの `state_json` カラム内に格納——DAG 機能に DB スキーマ移行は不要。

- **分離されたディスパッチ**：ステップは既存の spawn パイプラインを通じて分離された子エージェントセッションを spawn して実行。結果は announce/settle-wake パイプラインを通じて還流。

- **べき等リジューム**：`(flow_id, step_id, child_session_key, result, step_outcome)` タプルをフィンガープリント化。重複配信は二度注入されない（チェーンのステップは同じ子セッションを共有する）。

- **エラー即テキスト契約**：ツールは LLM に業務エラーを raise しない。`Error:` プレフィックス付きの人間可読文字列を返す。



---



## アーキテクチャ



```

agent/tools/taskflow/

├── __init__.py              # パッケージエクスポート（ビルダー + 11 モジュール関数）

├── config.py                # TaskFlowStatus、StepStatus 列挙型、TERMINAL_STATUSES、TABLE_NAME

├── self_eval.py             # オプトイン 1〜10 採点自評価（完了判定器ではない）

├── evidence_collector.py    # 決定的 handoff 事実確認 + evidence 要約

├── registry/

│   ├── __init__.py

│   └── store_sqlite.py      # SQLite 永続化：create/get/update、WAL、busy_timeout、

│                            #   FlowConflictError/FlowNotFoundError/FlowExistsError、

│                            #   同期パス（get_flow_sync）

└── tools/

    ├── __init__.py           # build_taskflow_tools() → 3 ツール、scope=main_only

    ├── _dispatch.py          # monkeypatch 可能なディスパッチシーム（spawn_subagent_direct）

    ├── _shared.py            # DAG ヘルパー + 競合リトライ永続化

    ├── taskflow_merged.py    # モデル面ディスパッチャ: taskflow / taskflow_inspect

    ├── taskflow_create.py    # フロー作成、初期リビジョン 1

    ├── taskflow_run_task.py  # ステップ登録 + ディスパッチ（または依存未満足でブロック）

    ├── taskflow_dispatch.py  # 複数の準備完了ステップをバッチディスパッチ

    ├── taskflow_wait_all.py  # フロー全体の有界待機（自動ディスパッチ波 + 再試行）

    ├── taskflow_resume.py    # 結果注入、完了マーク、後続アンロック（べき等）

    ├── taskflow_set_waiting.py # フローを waiting 状態に移行

    ├── taskflow_summary.py   # 読み取り専用再読み（競合後の再読みにも使用）

    ├── taskflow_progress.py  # 読み取り専用の進捗レポート

    ├── taskflow_budget.py    # トークン/コスト予算の照会と設定

    ├── taskflow_update_steps.py # ステップリストの完全置換

    ├── taskflow_list.py      # セッション単位のフローボード

    ├── taskflow_finish.py    # 完了マーク（終端状態）

    ├── taskflow_fail.py      # 失敗マーク（終端状態）

    └── taskflow_cancel.py    # フロー取消（終端状態）

```



### 登録



ツールは `agent/tools/taskflow/tools/__init__.py` の `build_taskflow_tools()` で登録され、3 つのグループ化ツールを `metadata = {"scope": "main_only"}` および `handle_tool_error = True` タグ付きで返します。サブエージェントのツールポリシーはこれらを無条件で破棄——メインエージェントのみが共有フロー状態を管理します。



---



## 状態機械



### フロー状態（`TaskFlowStatus`）



```

running ──→ waiting ──→ running（taskflow(action="resume") 経由）

  │                       └──→ done    （taskflow(action="finish")、終端）

  │                       └──→ failed  （taskflow(action="fail")、終端）

  │                       └──→ cancelled（taskflow(action="cancel")、終端）

  └──→ done / failed / cancelled（running から直接）

```



終端状態（`done`、`failed`、`cancelled`）は不変：全変更ツールは状態変更前に `is_terminal(status)` をチェックし、`Error: TaskFlow '<id>' is terminal (status=...); no further mutations allowed` を返します。



### ステップ状態（`StepStatus`）



```

blocked → ready → dispatched → done

```



| 状態          | 意味                                                                             | 遷移トリガー                                                   |

| ------------- | -------------------------------------------------------------------------------- | -------------------------------------------------------------- |

| `blocked`     | 依存関係がまだすべて `done` ではない；`taskflow(action="run_task")` は登録のみ、spawn なし | `taskflow(action="resume")` が依存関係満了時にアンロック                 |

| `ready`       | 依存関係満た済み、ディスパッチ待ち                                               | `taskflow(action="dispatch")` がディスパッチ                             |

| `dispatched`  | 分離された子セッションが spawn 済み、`child_session_key` 永続化済み              | `taskflow(action="resume")` が結果注入                                   |

| `done`        | 結果が `taskflow(action="resume")` で注入され、**かつ設定された品質ゲートをすべて通過**    | （このステップの終端状態）                                     |

| `failed`      | 確定的な失敗：呼び出し側が `step_outcome="failure"` を宣言、または `response_schema` の結果が再試行予算を使い切っても不適合 | （このステップの終端状態。依存側は `blocked` のまま）          |

| `skipped`     | `step_outcome="skipped"` の宣言、または依存がスキップ/キャンセルされた（スキップは下流へ連鎖） | （このステップの終端状態）                                     |

| `cancelled`   | ステップ完了前に `taskflow(action="cancel")` がフローをキャンセル                          | （このステップの終端状態）                                     |



> `done` は「結果が注入され、そのステップに設定された品質ゲートをすべて通過した」ことを意味します。**期待が何も設定されていない**場合（`response_schema`、`judge_criteria`/`validation_criteria`、`retry_policy`）は従来どおり「結果が注入された」に退化するため、呼び出し側が `step_outcome="failure"` を宣言しない限り、失敗した子でも `done` になり得ます。 各ゲートが何をするかを含む完全な規則は[判定ゲート](../gates/README.ja.md)にあります。

> CompletionJudge の予算切れ（子の goal loop が `goal_max_turns` を使い切っても `DONE` にならない場合）は `step_outcome="blocked"` として報告され、`failure` でも `OK` でもありません。子は実際に作業しているため、ステップは部分結果を読める状態で保持され、依存側は `blocked` のまま残り、エージェントが再試行・再計画・キャンセルを選べます。`failed` は確定的な失敗または修復不能な schema 不一致に限定されます。

>

> `failed`・`skipped`・`cancelled` はいずれも依存側をアンロックしません。`failed` の依存は依存側を `blocked` のまま残し（失敗を黙って飛ばしてはいけない）、`skipped`/`cancelled` の依存は `skipped` を依存側へ連鎖させ、死んだ枝をその場で決着させてフローを永遠に待たせません。



### 期待 → 実績の閉ループ



ステップは**期待**を持てるようになり、resume 経路が**実績**を対にして記録するため、「このステップは要求どおりにやったか」がフロー状態だけで答えられます。



期待フィールド（すべて任意、`taskflow(action="run_task")` が書き込み、ステップに保存）：



| フィールド            | 意味                                                                                     |

| --------------------- | ---------------------------------------------------------------------------------------- |

| `response_schema`     | 構造化結果が満たすべき JSON Schema（Tier 1）。spawn 層の `output_schema` として子エージェントの出力契約にもなります。 |

| `judge_criteria`      | LLM ステップ判定器に渡す自然言語の合格基準（Tier 2）。`judge_model` で判定器のモデルを上書きできます。 |

| `expected_params`     | そのステップが扱うはずの構造化入力（記録のみで、強制はしません）。                        |

| `input_bindings`      | `{"param": "step-A.structured_result.files"}`——上流の構造化結果を `## Input parameters` ブロックとして、このステップのタスク本文に追記します。 |

| `validation_criteria` | 旧来のテキスト基準。存在すれば判定されます（`judge_criteria` が無い場合に使用）。        |

| `retry_policy`        | 既存の失敗再試行ポリシー（`max_retries`、`retry_delay_seconds`、`retry_on`）。            |

| `file_deps`           | このステップの検証が依存するプロジェクト相対のソースファイル。他のステップがそのいずれかを書くと、finish 時の再検証でこのステップが優先されます。 |



実績フィールド（`taskflow(action="resume")` が結果エントリに書き込み）：



| フィールド          | 意味                                                                          |

| ------------------- | ----------------------------------------------------------------------------- |

| `step_id`           | 対にするためのキー：この結果はどのステップのものか。                          |

| `structured_result` | 解析された構造化値（呼び出し側の `structured_result` または `result` 由来）。 |

| `schema_validated`  | `true` / `false` / `null`（schema 未設定）——Tier 1 の判定結果。               |

| `step_outcome`      | 呼び出し側が宣言した場合に記録（`success` / `failure` / `partial` / `skipped` / `blocked`）。 |



2 層の品質ゲートはこの順に連結され、どちらもステップ単位でオプトインです（実行順序は下の `taskflow(action="resume")` を参照）。



### 従来ステップの互換性



`status` フィールドを持たないステップは `step_status()` で処理：`child_session_key` を持つステップは `dispatched`、それ以外は `ready` として扱われます。フィールドを持たないフローとの後方互換性を保ちます。



---



## ツールファミリー（3 個のツール）



### taskflow(action="create")



```python

async def taskflow(action="create", flow_id: str, description: str = "", initial_state: dict | None = None,
                         deadline_hours: float | None = None, resumed_from: str | None = None) -> str

```



永続的フローを `INITIAL_REVISION = 1`、状態 `running` で作成。フロー id、状態、リビジョンを返します。同じ id の非終端フローは冪等な成功（`TaskFlow already exists ...`）を返します。終端フローは新しい id か `resumed_from` を求めるエラーを返します。



新しいフローが以前のフローを**置き換える**場合は `resumed_from=<前駆 flow_id>` を渡します：新フローは `resumed_from` を記録し、前駆には `superseded_by` が刻まれます——[フロー系譜](#フロー系譜)参照。未知の前駆は何かを作成する前に拒否され、自己参照も拒否されます。



リソース上限（ここで強制、超過時は `Error:` テキスト）: フローあたり最大 `TASKFLOW_INFRA["max_steps_per_flow"]`（20）ステップ、セッションあたり最大 `TASKFLOW_INFRA["max_flows_per_session"]`（20）の**アクティブ**フロー——running/waiting のみが対象で、完了・キャンセル済みフローはスロットを解放します（置き換えられたフローも同様）。`taskflow(action="plan")` はプランナー呼び出しを消費する前に同じフロー数上限を適用します。



### taskflow(action="plan")

TaskFlow プランナーに依存順のステップ一覧を生成させ、安定 id `plan-<sha256(session_id + goal)[:10]>` でフローを作成して todo ルートを束縛し、**初期 ready ステップをすべて自動 dispatch** します（依存のない兄弟）。手動 `taskflow(action="dispatch")` と同じバッチ経路を使います。`depends_on` が未充足のステップは `blocked` のままです。個々の spawn 失敗は fail-open で、そのステップは `ready` のまま残ります。返される plan は dispatch 後の状態と自動 dispatch された id を示します。計画された step は `auto: false`（既定 `true`）を持てます：plan/resume/replan/update_steps は自動 dispatch せず、メインエージェントが上流結果を確認して `taskflow(action="dispatch", step_ids=[...])` を明示的に呼ぶまで `READY` のまま残り、`wait_all` と完了 drain のヒントが `Manual dispatch checkpoint` として明示します。フロー作成前に、プランナー prompt は完全な元タスクのハード制約（ラッパー末尾を含む）を受け取り、解析後に推移的 `depends_on` を約簡し、その制約・独立分岐間で重複する書き込みパス・単一ファイルの過剰分割を検証します——違反時は 1 回修正リトライし、なお違反ならフローを作成せず失敗します。dispatch される子タスクには `## Hard constraints (authoritative)` ブロックが注入されます。



### taskflow(action="run_task")



```python

async def taskflow(action="run_task",
    flow_id: str, task: str, label: str | None = None,

    expected_revision: int | None = None,

    depends_on: list[str] | None = None,

    validation_criteria: str | None = None,

    retry_policy: dict | None = None,

    aggregate_deps: bool = False,

    response_schema: dict | None = None,

    expected_params: dict | None = None,

    input_bindings: dict | None = None,

    judge_criteria: str | None = None,

    judge_model: str | None = None,

    functional_role: str | None = None,

    step_model: str | None = None,

    step_timeout_seconds: float | None = None,

    priority: int | None = None,

    session_id: Annotated[str, InjectedState("session_id")] = "",

) -> str

```



フローにステップを登録し、分離された子エージェントへディスパッチします。ステップ id は `step-1`、`step-2` の順に自動採番されます。



- **依存なし**（または満た済み）→ 直ちに `dispatched`（子を spawn）。

- **依存未満** → `blocked` として登録し spawn しません。未知の依存 id は spawn や状態変更の前に拒否されます。

- **期待パラメータ** はステップに保存され resume で効きます：`response_schema`（spawn 層には `output_schema` として渡されます）、`judge_criteria` / `judge_model`、`expected_params`、`input_bindings`。

- **実行メタ情報** は子へ引き継がれます：`functional_role`（researcher / executor / librarian / general）、`step_model`、`step_timeout_seconds`。`priority` はディスパッチ順のヒントです。

- 指定しなかったフィールドはステップに書かれません。これが「期待を持たないフローは閉ループ導入前とバイト単位で同じ」である理由です。

- `step_id`、`child_session_key`、`revision` を返します（ブロック時は `pending=[...]` で未充足の依存を列挙）。

### taskflow(action="dispatch")



```python

async def taskflow(action="dispatch",
    flow_id: str, step_ids: list[str],

    expected_revision: int | None = None,

    session_id: Annotated[str, InjectedState("session_id")] = "",

) -> str

```



1 つ以上の現在準備完了ステップをバッチディスパッチ。ステップが `ready` の場合、または `blocked` で依存関係が満たされた場合（**依存が無い**判断ブロックのステップ——ジャッジが止めた、または子が `budget_exhausted` で終わった——を含む）にディスパッチ可能。その再ディスパッチがサポートされたリトライ経路です（通常は `taskflow(action="update_steps")` でタスクを書き換えた後）。



- **全か無かの検証**：全ての id を spawn 前に検証。未知の id、ディスパッチ済み/完了ステップ、依存未満足のブロックステップは呼び出し全体を拒否、spawn ゼロ。拒否メッセージはまだ `done` でない上流ステップ id を明示します。

- **バッチ途中失敗**：spawn がバッチ途中で失敗した場合、成功した spawn は 1 回の `update_flow` で永続化し、子エージェントを欠落させない。エラーは失敗およびディスパッチ済みステップ id を明示。

- フロー級の `child_session_key` は意図的に変更しない——ステップ毎の child key が権威ソース。



### taskflow(action="wait_all")



```python

async def taskflow(action="wait_all",
    flow_id: str,

    poll_interval_seconds: float = 0.5,

    session_id: Annotated[str, InjectedState("session_id")] = "",

) -> str

```



このフローが完了または停止点に達するまで待機：ディスパッチ済みステップが残らなくなる（自動ディスパッチされる下流波と再試行置換を追跡）、フローが終端になる、またはタイムアウトするまで。このフローのディスパッチ済みステップに記録された子セッションのみをポーリング——無関係なバックグラウンド子エージェントは戻りをブロックしない。



- 未知/不在の run は完了済みとして扱う（ハングしない）。

- フローが停止したとき、レポートはフロー状態、状態別カウント、未完了ステップごとのステータスとブロック/失敗理由、次のアクション（finish / dispatch / resume / replan）を返します。
- タイムアウト時は部分レポートを返して再度 `wait_all` を呼ぶよう求めます；確定済みの子がまだ `dispatched` と表示される場合は、`taskflow(action="resume")` を呼べます。

- ディスパッチ済みステップが 1 つも無い場合は即座に、状態別カウントと次の行動（ready / 依存充足済み blocked のディスパッチ、上流子の resume、終端フローなら finish）を返します——空の一言応答にはしません。

- 統合された `taskflow` ツールはアクション単位の `skip_heartbeat_actions=('wait_all',)` を持ち（旧 `taskflow_wait_all` は `skip_heartbeat=True`）、長時間待機で stale ハートビート kill が発生しません。

- 既定の期限は設定された最大 spawn 深度で DAG クリティカルパスから計算されます：各ノードは `step_timeout_seconds`（または最大深度サブツリーバジェット、既定 5400 秒）＋ 30 秒のオーバーヘッドを寄与し、直列は加算・並列は最大を採用します。明示的な直接/内部 timeout は深度 1 のみで計算したクリティカルパス下限（未指定ステップ既定 1800 秒）と既定の最大深度クリティカルパス上限の間にクランプされ、既定より短くできますが下限未満・上限超えにはできません。モデル向け `taskflow` schema は `timeout_seconds` を隠して破棄するため、メインエージェントは待機を短縮できません。

- レジストリシーム（`get_run_by_child_session_key` / `is_live_unended_run`）は遅延インポートかつ注入可能でテスト容易化。



### taskflow(action="resume")



```python

async def taskflow(action="resume",
    flow_id: str, child_session_key: str = "", result: str = "",

    expected_revision: int | None = None, token_usage: dict | None = None,

    validation_criteria: str | None = None,

    structured_result: dict | None = None,

    step_outcome: str | None = None,

    auto_dispatch: bool = True,

) -> str

```



完了した子セッションの結果をフロー状態に注入します（冪等）。results に `{child_session_key, result, result_hash, injected_at, step_id, schema_validated}` を追記します（判明していれば `structured_result` / `step_outcome` も）。フローが `waiting` なら `running` に戻します。



**実行順序** — ゲートは連結し、すべてステップ単位のオプトインです：`retry_policy`（分類された失敗、または `schema_validated=false` が、**判定呼び出しの前に**代替の子へ再ディスパッチ）→ `response_schema`（Tier 1、無料で検証。不一致は `schema_error` リトライ）→ `judge_criteria` / `validation_criteria`（Tier 2、補助 LLM の判定器）→ 呼び出し側が宣言する `step_outcome`（これらすべてに優先）。判定・予算・エビデンスを考慮した判定プロンプト・フェイルオープン規則・`done` の実際の意味は[判定ゲート](../gates/README.ja.md)にまとめています。



**DAG の記帳**：ゲート通過時は該当ステップを `done` にして `unlock_dependents()` を呼び、依存が満たされた `blocked` ステップを `ready` に移します。`failed` のステップは依存側を `blocked` のまま残し、`skipped`/`cancelled` のステップは `skipped` を依存側へ連鎖させます。アンロックされたステップ id を返します。書き込みは競合リトライ時に既に確定した判定を新読みの状態へ再適用するため、2 つの子が同時に完了しても両方の結果が着地します（[生成済み子エージェントを伴う競合リトライ](#生成済み子エージェントを伴う競合リトライ)参照）。`auto_dispatch=True`（既定）では ready 集合全体が直ちに有界の同時バッチで spawn されます——[自動ディスパッチの波](#自動ディスパッチの波taskflowactionresume)参照。`auto_dispatch=False` ならアンロックのみで、呼び出し側が `taskflow(action="dispatch")` で明示的に行います。

### taskflow(action="set_waiting")



```python

async def taskflow(action="set_waiting",
    flow_id: str, wait_reason: str = "",

    expected_revision: int | None = None,

) -> str

```



フローを `waiting` 状態に移行し、待機理由を記録。待機ペイロードは `taskflow(action="resume")` でクリア。



### taskflow_inspect(action="summary")



```python

async def taskflow_inspect(action="summary", flow_id: str) -> str
```



フロー状態全体を読み取り専用で再読します：status、revision、child_session_key、description、全ステップ（status、depends_on、child_session_key に加え、設定された期待——`response_schema` の properties/required、`judge_criteria`、`judge_model`、`input_bindings`、`expected_params`、実行メタ情報、および `block_reason` / `fail_reason` / `skip_reason`）、ステータス別件数、results（各エントリの `step_id`、`schema_validated`、`structured_result`、`step_outcome`、`judge_verdict` / `judge_reason`、記録があれば `token_usage`）、wait ペイロード、summary、failure_reason、cancel_reason。リビジョン競合後の指定再読ステップでもあります。

### taskflow_inspect(action="progress")



```python

async def taskflow_inspect(action="progress", flow_id: str) -> str
```



読み取り専用の完了レポート：完了率、ステータス内訳の全体（`done` / `dispatched` / `ready` / `blocked` / `failed` / `skipped` / `cancelled`）、着手すべき次のステップ、そして **Needs a decision** リスト——`failed` / `blocked` / `skipped` / `cancelled` の各ステップを記録された理由とともに列挙します。`done` ステップが 2 つ以上 `dispatched_at` を持つ場合は残り時間の推定も出します。フローは決して変更しません。

### taskflow(action="budget")



```python

async def taskflow(action="budget",
    flow_id: str, action: str = "query", token_budget: int | None = None,

    expected_revision: int | None = None,

) -> str

```



フローのトークン/コスト予算を照会（`query`）または設定（`set`）します。`query` は `total_tokens`、`total_cost`、予算、残りトークン、ステータス（`ok` / 80% で `WARNING` / `EXCEEDED`）を報告し、`set` は正の `token_budget` を要求して楽観的ロック経由で書き込みます。



### taskflow(action="update_steps")



```python

async def taskflow(action="update_steps",
    flow_id: str, steps: list[dict],

    expected_revision: int | None = None,
    auto_dispatch: bool = True,

) -> str

```



フローのステップリストを完全置換します（TaskFlow における `todo` 相当）：ステップの追加・削除・並べ替え、`task`/`depends_on` の書き換えが可能です。依存が満たされた ready ステップは更新後に自動ディスパッチされます（`auto_dispatch=false` または step の `auto: false` を除く；`taskflow(action="dispatch")` は失敗 spawn の再試行や保留/チェックポイント step の dispatch に使用）。安全規則により `dispatched` ステップは `child_session_key` に束縛されたままとなり、`done` ステップの書き換えは拒否されます。子がまだ実行中の `dispatched` ステップを削除すると成功しますが、子キーを示す非ブロッキングの `Warning:` を返します。



### taskflow_inspect(action="list")



```python

async def taskflow_inspect(action="list", status_filter: str = "active") -> str
```



このセッションのフローの読み取り専用ボード：`"active"`（running + waiting）、`"all"`（終端ステータスを含む）、または正確なステータス名。すべての読み取りは所有する `session_id` で SQL フィルタされ、レンダリング表は説明を 40 文字に制限し、flow 行の `updated_at` を読みます（値の無い旧行は従来の活動スタンプへフォールバック）。



### taskflow(action="finish") / taskflow(action="fail") / taskflow(action="cancel")



```python

async def taskflow(action="finish", flow_id: str, summary: str = "", expected_revision: int | None = None) -> str

async def taskflow(action="fail", flow_id: str, reason: str = "", expected_revision: int | None = None) -> str
async def taskflow(action="cancel", flow_id: str, reason: str = "", expected_revision: int | None = None) -> str
```



終端遷移。`finish` は `summary`、`fail` は `failure_reason`、`cancel` は `cancel_reason` を記録します。ディスパッチ済みの子セッションは動き続けることがありますが、フローが終端に達すると `taskflow(action="resume")` は結果を拒否します。finish/fail/cancel の前に注入してください。



`finish` は DONE への遷移を複数のチェックで順に守ります——**A** すべてのステップが `done` か `blocked`；**B** 未解決ステップを残さない（`failed`・`skipped`・`cancelled`・`blocked` は id と記録された理由つきで報告）；**C** `evidence_reconciliation`——Phase 1 は handoff と台帳の矛盾および `FAIL` / `[broken]` / `[stale]` 行を決定的に拒否し、台帳が読めない場合は `evidence_unavailable` でハード拒否します（空で読める台帳のみ通過）。Phase 2 はオプトインの目標判定（旧 Gate E を吸収）で、ステップ数が `EVIDENCE_RECONCILIATION["min_steps"]`（3）以上のときのみ走ります。リプレイと Phase 2 はフェイルオープンですが、Phase 1 の証跡読み取りは例外です。拒否理由と Phase 2 の契約は[判定ゲート](../gates/README.ja.md)にまとめています。







`cancel` は終端化の前に、未完了のすべてのステップを `cancelled`（キャンセル理由付き）にします。フロー終了後もステップ状態が `ready` / `dispatched` / `blocked` を主張し続けないためです。

---



## 楽観的ロックと競合リトライ



全変更操作は `UPDATE ... WHERE flow_id = ? AND expected_revision = ?` で実行。更新がゼロ行にマッチした場合、書き込みが競合した（またはフローが消失した）：



- **`FlowConflictError`**：最新リビジョンを保持し、呼び出し側が再読みしてリトライ可能。エラーテキストに埋め込まれた値を直接使用可能：`expected_revision=2 but latest revision=3; re-read with taskflow_inspect(action="summary") and retry with expected_revision=3`。

- **`FlowNotFoundError`**：フローが削除された。



**リトライフロー**（LLM 視点）：



1. `taskflow_inspect(action="summary", flow_id)` を呼んで再読みし、最新 `revision` を取得。

2. `expected_revision=<最新リビジョン>` で変更を再適用。

3. 競合エラーテキストに直接使用可能なリトライ値が含まれる。



終端フローは不変：全変更ツールは状態変更前に `is_terminal(status)` をチェック。



---



## DAG 依存関係システム



DAG フィールドは完全に `state_json` 内に存在（DB 移行不要）。`StepStatus` 列挙型が `blocked` / `ready` / `dispatched` / `done` / `failed` / `skipped` / `cancelled` の 7 状態を定義し、`_shared.py` の 3 つの純粋関数が遷移を管理：



### deps_satisfied(step, steps) → bool



全ての `depends_on` id が `steps` 内に存在し `done` の場合に True。`depends_on` が不在/空は自明に満たされる。未知の dep id は決して満たされない。**自己依存は決して満たされず**、自己参照ステップを安全に blocked のまま保持し、無限アンロックループを生じない。



### mark_step_done(steps, child_session_key) → str | None



`child_session_key` にマッチするステップを `done` にマーク。べき等：同一 key への重複呼び出しは同じステップ id を返す。該当する child key を持つステップがない場合は `None` を返す。



### unlock_dependents(steps) → list[str]



`steps` を**1 回だけ**走査し、依存が満たされた `blocked` ステップを `ready` に移し、今回アンロックしたステップ id を返します。単一パスなので依存サイクルが無限ループになることはありません。アンロックは**失敗を認識**します：`failed` で終わった（あるいはまだ `blocked` / 実行中の）依存は依存側を `blocked` のままにし、`skipped` または `cancelled` の依存は `skip_reason` とともに `skipped` を依存側へ連鎖させます——死んだ枝はその場で決着し、フローが永遠に待つことはありません。

---



### 合成——`aggregate_deps`



`taskflow(action="run_task")` に `aggregate_deps=true` を渡すと、合成ステップは依存ステップの記録済み結果をディスパッチされるタスク本文へ受け取ります。集約は `agent/tools/taskflow/tools/_shared.py::build_task_with_dep_results(step, steps, results)` が構築します。`depends_on` 順に各依存ステップの `child_session_key` を flow の `{child_session_key, result, result_hash}` 台帳に照合し、`## Upstream Results` 見出しの下へ追記します。記録済み結果のない依存は `no result recorded` プレースホルダになります。



フラグはステップに保存されるため、`taskflow(action="dispatch")`、CompletionJudge の `failed` リトライ、再試行ポリシー経路はいずれも保存済み `task` を書き換えずに集約を再導出します。既定（`aggregate_deps` が無い、または false）ではディスパッチ本文は変更されません。



## 並列ステップ実行



2 つのツールが独立ステップの並列実行を可能に：



### バッチディスパッチ（`taskflow(action="dispatch")`）



全 spawn の前にバッチ全体を検証（全か無か）。その後バッチは共有の `_dispatch.dispatch_child` シームを通じて**同時に** spawn し、同時実行数は `TASKFLOW_INFRA["max_parallel_dispatch"]`（既定 4、3〜4 分岐のファンアウトに合わせる：SUBAGENT レーンがグローバルな背圧であり、この上限は同時に何個の spawn 呼び出しが飛行中かを決めるだけ）で制限されます。1 つの spawn の失敗はもはや兄弟を中止させません——成功した子はすべて 1 回の `update_flow` で永続化され、失敗したステップ id はすべて応答に列挙されます（`Error: dispatch failed for step_id(s) …; dispatched=[…]`）。失敗したステップには永続マーカー `last_spawn_error`（+ `last_spawn_failed_at`）が付きます——何かが spawn できた場合は同じ書き込みで、全滅時はマーカー専用の書き込み——成功した dispatch は両方を消すため、board は「再試行対象」と「次の自動 wave が起動する作業」を区別できます。`apply_dispatched_steps()` ヘルパーが新読みのステップリストに記録済みディスパッチステップペイロードを再適用し、`step_id` でマッチ——spawn 済み子エージェントが同時書き込みによるステップリスト書き換えで失われることはない。`max_parallel_dispatch = 1` は歴史的な順次動作を正確に再現します。



### 自動ディスパッチの波（`taskflow(action="resume")`）



resume はアンロックした依存側だけでなく、**ready 集合全体**を起動します（`auto_dispatch=True`、既定）：`newly_ready ∪ all_ready` —— 今回 unlock した下流と、以前から `ready` だが未 dispatch だった兄弟 —— を同じシームと同じ `max_parallel_dispatch` 上限で同時に spawn します。`auto_dispatch=False` で従来の「unlock のみ/新規 unlock のみ」動作に戻せます。spawn した子キーは CAS リトライ書き込み（`update_flow_with_conflict_retry`）で永続化されるため、同時書き込みがそれらを落とすことはできません。各ステップのディスパッチ方法は `taskflow(action="dispatch")` と完全に同じです（タスクバインディング + 判定フィードバック）。失敗は報告されるだけで例外にはなりません：spawn できなかったステップは `ready` のまま残り、resume の応答に `auto_dispatch_failed=<step_id>: <error>` が付いて手動リトライでき、さらに `last_spawn_error` マーカーが付くので board は再試行対象として示し続けます（後で成功すればマーカーは消えます）。`auto: false` のステップは波から除外され `READY` のまま明示的な dispatch を待ちます。既に dispatched のステップは除外されフローロック内で再確認されるため、広い走査でも spawn は正確に 1 回です。



### フロー全体の有界待機（`taskflow(action="wait_all")`）



フロー全体スコープ：このフローのディスパッチ済みステップに記録された子セッションのみをポーリングし、自動ディスパッチされる下流波と再試行置換を追跡して、ディスパッチ済みステップが残らなくなるか、フローが終端になるか、タイムアウトするまで待つ。無関係なバックグラウンド子エージェントでブロックしない。ポーリング間隔に下限設定（最小 `0.05s`）。未知/不在の run は完了済みとして扱う（ハングしない）。タイムアウト時は部分レポートを返す。



---



### ライブ進捗



ステップは **フローのフラットなリスト**として報告されます。各行は `step_id`・タスク本文・ステータスのみを持ち、ステータス別の集計も添えられます（`agent/tools/taskflow/progress_push.py`）。スケジューラは各ステップ自身の依存で解除し、ウェーブ／ラウンドの投影は存在しないため、payload がステップ群の間のバリアを示唆することはありません。



チャット右上の進捗フロート（既定ではピルに折りたたみ）が、これらのフラットなステップとセッションの ToDo リストを表示します。両方とも WebSocket で届きます。タスクフローの変更のたびに `taskflow_updated` を push し、そのペイロードは `taskflow_refresh` の応答と同一なので、再接続後は 1 フレームで復元できます。ポーリングはありません。



## べき等リジューム



`taskflow(action="resume")` は `(flow_id, step_id, child_session_key, result, step_outcome)` タプルを SHA-256 で 16 ヘックス文字に切り詰めてフィンガープリント化。注入前にフローの `results` リストに同じ `result_hash` が存在するか確認。存在する場合、呼び出しは no-op：再注入もリビジョン増分も行わない。これにより announce パイプラインの重複配信が安全になる——重複配信が状態を破損しない。



---



## 生成済み子エージェントを伴う競合リトライ



子セッションが既に spawn 済みだが、楽観的ロックの書き込みが競合に敗れた場合、子エージェントは決して黙って破棄されない。`_shared.py` の `update_flow_with_conflict_retry()` がこれを処理：



1. spawn 成功後、呼び出し側が `build_state` コールバックでこの関数を呼ぶ。

2. `FlowConflictError` 時：フローを再読みし、最新データに対して `build_state(fresh_flow, attempt)` を再呼び出し、最大 `PERSIST_MAX_ATTEMPTS = 3` 回までリトライ。

3. `FlowNotFoundError` または終端状態の新フロー時：spawn 済みの全 `child_session_key` を名指したエラーを返す——呼び出し側は key で回復すべき、再ディスパッチすべきではない。

4. リトライ回数枯渇時：同様に全 child key を名指したエラーを返す。



`build_state` コールバックは新フローと試行回数を受け取り、最新データに対して状態を再構築可能（例：現在のステップ数に基づき `step_id` を再割り当て）。



---



## フロー系譜



`task_flows` の 2 つの NULL 許容列がフローの進化を記録します（`resumed_from TEXT`、`superseded_by TEXT`。現在のスキーマにあり、系譜の無い行は NULL として読まれます）：



| 列 | 書き込み時 | 意味 |

| -- | ---------- | ---- |

| `resumed_from` | フロー作成時（`taskflow(action="create", resumed_from=…)`） | このフローが引き継ぐ前駆 flow_id |

| `superseded_by` | 後継の作成時、前駆に刻印 | このフローを置き換えた後継 flow_id |



書き込み点は**作成**パスであり、`taskflow(action="replan")` ではありません：replan はフローの残りステップを**その場で**再生成し（同一 `flow_id` に `update_flow_with_conflict_retry` を実行）、新しいフローを分岐しないため記録すべき系譜がありません。`taskflow(action="finish")` はどちらの列にも触れません——完了は終端状態であり、置き換えではありません。



帰結：`get_active_flows_sync` は置き換えられたフローを除外します（ステータスが `running`/`waiting` のままでも。継続エンフォーサー・進捗パネル・セッション単位のフロー数上限はすべてこの読み口を通ります）。一方 `get_all_flows_sync(session_id, "all")` は逆ポインタ付きで依然として表示します——履歴ビューはそれを保持します。`taskflow_inspect(action="summary")` は両ポインタを描画します（`resumed_from: …`、`superseded_by: …`）。逆ポインタの書き込みは通常のセッションスコープ UPDATE で、`expected_revision` を**意図的に増やしません**：系譜はメタデータであり、前駆のリビジョンを保持する呼び出し側を無効化してはならないからです。



---



## 永続化と接続ライフサイクル



`store_sqlite.py` はサブエージェントレジストリの設計図を踏襲：



- **データベース**：`src/data/registry.db` (`task_flows` table)

- **テーブル**：`task_flows(flow_id TEXT PK, state_json TEXT NOT NULL, wait_json TEXT, expected_revision INTEGER NOT NULL, status TEXT NOT NULL, child_session_key TEXT)`

- **WAL モード**：プロセス単位で `_switch_to_wal_if_needed()` により 1 回切り替え。ファイルが既に WAL の場合は pragma をスキップ。

- **ビジータイムアウト**：全接続で `5000ms`（最初のステートメント）。journal-mode 切替はこれを確実に尊重しないため、try/except で個別に許容。

- **非同期初期化**：プロセス単位 1 回、呼び出し元イベントループが所有する `asyncio.Lock` 配下で実行。他ループは `_initialized` をポーリング（他ループのロックに触れない——非スレッドセーフな `call_soon` ウェイクアップを回避）。

- **同期パス**：`get_flow_sync()` は標準ライブラリ `sqlite3` を使用し、`threading.Lock` で保護された 1 回限りのテーブル作成。失敗時はログ出力し `None` を返す（イベントループが存在しないシステムプロンプト注入用）。



---



## 既知の制限



- **`done` ≠ 成功**：ステップ `done` は「結果が注入され、**かつそのステップに設定された品質ゲートをすべて通過した**」ことを意味します。**期待が何も設定されていない**場合（`response_schema`、`judge_criteria`/`validation_criteria`、`retry_policy`）は従来の意味に退化するため、呼び出し側が `step_outcome="failure"` を宣言しない限り、失敗した子は `done` になります。閉ループに失敗を捕まえさせるには、期待を宣言する（`response_schema` の検証は判定器呼び出しより前で無料です）か結果を宣言します。`failed` は依存側をブロックし、`retry_policy` は予算が残る限り終了した子を再ディスパッチします（判定器は `block` 判定や予算枯渇で `blocked` を付けます）。 各ゲートが何をするかを含む完全な規則は[判定ゲート](../gates/README.ja.md)にあります。

- **`taskflow(action="wait_all")` タイムアウトはフロー全体の有界ポーリング**：完了しない子セッションが自動的にフローを失敗させることはない。タイムアウトは部分レポートを返し、再度 `wait_all` を呼ぶと待機を続ける。

- **ステップ id は順次割当**：登録時に `step-{len(steps)+1}` を割当。ステップが並行して追加される場合、id は競合リトライ時に `build_state` 内で再計算。
