# 🧩 TaskFlow エンジン — DAG、再試行、予算、締め切りとボード

[English](README.md) · [中文](README.zh.md) · [한국어](README.ko.md) · **日本語**

> [Long-Running Tasks](../README.ja.md) の一部：永続 DAG エンジン、ステップ再試行ポリシー、トークン/コスト予算、締め切り、結果検証、進捗レポート、アイドル検出、セッションボード。

---

## 🧩 TaskFlow DAG エンジン

### ステータス列挙（`agent/tools/taskflow/config.py`）

```python
TABLE_NAME = "task_flows"          # config.py:5
INITIAL_REVISION = 1               # config.py:8

class TaskFlowStatus(StrEnum):     # config.py:11
    RUNNING = "running"
    WAITING = "waiting"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"

class StepStatus(StrEnum):         # config.py:21
    BLOCKED = "blocked"
    READY = "ready"
    DISPATCHED = "dispatched"
    DONE = "done"
    FAILED = "failed"
    SKIPPED = "skipped"
    CANCELLED = "cancelled"

TERMINAL_STATUSES = frozenset({"done", "failed", "cancelled"})   # config.py:35
```

### テーブルスキーマ（`agent/tools/taskflow/registry/store_sqlite.py`）

```sql
CREATE TABLE IF NOT EXISTS task_flows (
    flow_id TEXT PRIMARY KEY,
    state_json TEXT NOT NULL,
    wait_json TEXT,
    expected_revision INTEGER NOT NULL,
    status TEXT NOT NULL,
    child_session_key TEXT,
    total_tokens INTEGER DEFAULT 0,
    total_cost REAL DEFAULT 0.0,
    token_budget INTEGER DEFAULT 0,
    deadline_ts REAL,
    session_id TEXT NOT NULL DEFAULT '',
    resumed_from TEXT,
    superseded_by TEXT,
    terminal_reason TEXT,
    updated_at REAL
);
```

DAG 自体（`steps[]`、`results[]`、`depends_on`、`creator_session_key`）は完全に `state_json` の中にあります——DAG フィールドの追加にスキーマ移行は不要です。トークン/コスト/締め切りの列は現在の `_CREATE_TABLE_SQL` スキーマにあります。`session_id` は分離列です（`idx_taskflow_session_status` が索引）：作成時に刻まれ、以後のすべての読み取り/変更がそれをフィルタします（`WHERE flow_id = ? AND session_id = ?`、`WHERE session_id = ? AND status IN (…)`）。WAL プラグマはプロセスごとに一度だけ切り替えられ、すべてのステートメントの前に `PRAGMA busy_timeout = 5000` が実行されます（`agent/tools/pub_base/sqlite_store.py:79-139`）。

### ステップ状態機械

```
blocked ──(依存満足)──▶ ready ──(ディスパッチ)──▶ dispatched ──(再開)──▶ done
```

| ステータス | 意味 | 設定主体 |
| :--- | :--- | :--- |
| `blocked` | 子が進めない：少なくとも 1 つの `depends_on` が `done` でない（子は生成されない）、**または** step の結果が証明されていない（`step_outcome="blocked"` / CompletionJudge の `failed` 判定）。下流は blocked のまま | `taskflow(action="run_task")` / `taskflow(action="resume")` / `taskflow(action="update_steps")` |
| `ready` | すべての依存が満たされ、ディスパッチ待ち | 登録時、または再開後の `unlock_dependents` |
| `dispatched` | 分離された子セッションが生成され、`child_session_key` と `dispatched_at` を記録 | `taskflow(action="run_task")` / `taskflow(action="dispatch")` |
| `done` | `taskflow(action="resume")` によって結果が注入された | `taskflow(action="resume")` |
| `failed` | 確定的な失敗（`step_outcome="failure"`、または schema/判定器の再試行予算切れ）。依存側は `blocked` のまま | `taskflow(action="resume")` |
| `skipped` | スキップ宣言、または依存がスキップ/キャンセルされ下流へ連鎖 | `taskflow(action="resume")` / `unlock_dependents` |
| `cancelled` | ステップ完了前にフローがキャンセルされた | `taskflow(action="cancel")` |

`done` の意味は**「結果が注入された」**であり、「子が成功した」ではありません（[既知の制限](../README.ja.md#-既知の制限)を参照）。`status` フィールドを持たない旧ステップは導出されます：`child_session_key` を持つステップは `dispatched`、それ以外は `ready` とみなされます（`_shared.py:85`、`step_status`）。

### `depends_on` の意味論

`deps_satisfied(step, steps)`（`_shared.py:99`）は、すべての `depends_on` id が現在のステップ一覧に存在し**かつ** `done` である場合にのみ真です。`depends_on` が欠落/空なら自明に満たされます。未知の依存 id は決して満たされず、**自己依存も決して満たされません**——そのため自己参照ステップはアンロックループに陥らず安全にブロックされ続けます。`unlock_dependents(steps)`（`_shared.py:137`）はリストを**一度だけ走査**するため、依存サイクルがループすることを構造的に防ぎます。`taskflow(action="run_task")` はディスパッチや状態変更の**前に**未知の依存 id を拒否します。

### ツールファミリ（3 つのグループ化ツール）

モデル面は 3 つのグループ化ディスパッチャ（`taskflow`、`taskflow`、`taskflow_inspect`）で、その下に 16 の `async` モジュール関数があります。モジュール関数は引き続き `@tool("taskflow_…")` でデコレートされ、`build_taskflow_tools()` が `metadata={"scope": "main_only"}` と `handle_tool_error=True` を付与します。共有 flow 状態を管理できるのはメインエージェントだけで、サブエージェントのツールポリシーはファミリ全体を無条件に除外します。

| ツール | 目的 |
| :--- | :--- |
| `taskflow(action="create")` | リビジョン 1 で flow を作成；任意で `deadline_hours` を設定 |
| `taskflow(action="run_task")` | ステップを登録（任意で `validation_criteria` / `retry_policy`）してディスパッチ（または `blocked` として記録） |
| `taskflow(action="dispatch")` | 複数の準備完了ステップをオール・オア・ナッシングで一括ディスパッチ |
| `taskflow(action="update_steps")` | steps リストを全置換（追加/削除/並べ替え/task・depends_on の書き換え；dispatched/done の安全規則；孤児 child 警告；`auto_dispatch=False` を除き ready ステップを自動ディスパッチ） |
| `taskflow(action="wait_all")` | flow 全体の有界待機で、ディスパッチ済みステップが残らなくなるまで待つ（自動ディスパッチ波とポリシー付きステップの自動再試行を追跡） |
| `taskflow(action="resume")` | 子の結果を冪等に注入し、後続をアンロックし、トークンを集計（失敗認識の再試行 + CompletionJudge 判定） |
| `taskflow(action="set_waiting")` | 理由付きで flow を `waiting` に停める |
| `taskflow_inspect(action="summary")` | 読み取り専用の再読込（競合後の再読込にも使う） |
| `taskflow_inspect(action="progress")` | 人間可読な進捗/完了レポート |
| `taskflow(action="budget")` | トークン/コスト予算の照会または設定 |
| `taskflow_inspect(action="list")` | このセッションのボード（`active` / `all` / ステータス名） |
| `taskflow(action="finish")` / `taskflow(action="fail")` / `taskflow(action="cancel")` | 終端遷移 |

```python
# agent/tools/taskflow/tools/taskflow_run_task.py:40
async def taskflow_run_task(
    flow_id: str,
    task: str,
    label: str | None = None,
    expected_revision: int | None = None,
    depends_on: list[str] | None = None,
    validation_criteria: str | None = None,
    retry_policy: dict | None = None,
    session_id: SessionId = "",
) -> str
```

### ディスパッチ——`taskflow(action="dispatch")` の一括意味論

`taskflow(action="dispatch", flow_id, step_ids, expected_revision=None, session_id="")`（`taskflow_dispatch.py:36`）は、何かを生成する**前に****すべての** id を検証します。ステップが `ready` であるか、`blocked` でも依存が満たされていればディスパッチ可能です。未知の id、重複 id、すでに `dispatched`/`done` のステップは、呼び出し全体を拒否し、生成を一切行いません。成功時、ステップは共有の `_dispatch.dispatch_child` シーム（`_dispatch.py:10`）を通じて**同時**に生成され（`TASKFLOW_INFRA["max_parallel_dispatch"]` が上限）、**1 回**の `update_flow` 呼び出しで永続化されます。個々の spawn 失敗は兄弟を中断しません：成功した子は永続化され、エラーは失敗した step id とディスパッチ済み step id の両方を示します。flow レベルの `child_session_key` は意図的に変更しません——各ステップ自身の child key が権威です。`taskflow_plan` の初期 ready 集合もこの経路を通り、resume の全 ready 波は同じ flow ロックと検証を共有します。

`taskflow_plan` のプランナープロンプトは、検証/テスト専用の作業を隣接する実装ステップにまとめます（独立したロールや隔離環境が必要な場合を除く）。単純なチェックは実装ステップまたはメインエージェント自身の検証に残します。

### 合成——`aggregate_deps`

ステップは `taskflow(action="run_task")` で `aggregate_deps=true` を指定（ステップの `aggregate_deps` フィールドとして保存）して依存結果の集約を有効化できます。ディスパッチ時に `_shared.build_task_with_dep_results(step, steps, results)` がタスク本文へ `## Upstream Results` ブロックを追記します。`depends_on` 順に依存ごとの `### <dep_id>` セクションを生成し、依存の `child_session_key` を flow の `{child_session_key, result, result_hash}` レコードに照合して結果を取得します。記録済み結果のない依存は例外ではなく `no result recorded` プレースホルダを出力します。

このフラグは **オプトイン**です。指定しなければディスパッチされるタスクは従来のプレーンテキストとバイト単位で同一で、保存済みの `step["task"]` は決して書き換えられません。すべての再ディスパッチ経路は安定した依存結果から集約を再導出するため、一括ディスパッチ、CompletionJudge の `failed` リトライ、再試行ポリシー経路（`taskflow(action="resume")` + `taskflow(action="wait_all")`）はいずれも同じ集約テキストを再現します。

### 更新——`taskflow(action="update_steps")` の全置換

`taskflow(action="update_steps", flow_id, steps, expected_revision=None, auto_dispatch=True, session_id="")`（`taskflow_update_steps.py:191`）は flow の steps リストを全置換します（TaskFlow にとっての `todo`）：保存される DAG は渡したリストそのものになり、ステップの追加・削除・並べ替え・`task`/`depends_on` の書き換えができます。安全規則：`step_id` は一意で、各 `depends_on` は新しいリスト内に存在する id を参照する必要があります（自己依存は禁止）。`dispatched` ステップは `child_session_key` を保持し、`ready`/`blocked` へ降格できません。`done` ステップは task/depends_on/status を変更できません。新規ステップは `ready`/`blocked` のみで、依存が満たされた ready ステップは更新後に自動ディスパッチされます（`auto_dispatch=False` または step の `auto: false` を除く；失敗 spawn の再試行や保留/チェックポイント step の dispatch には `taskflow(action="dispatch")` を使います）。終端 flow は呼び出しを拒否します。実行中の `dispatched` ステップを削除すると成功しますが、非ブロッキングの `Warning:`（child key 付き）を返します——先に child を kill するか、`taskflow(action="wait_all")`/`taskflow(action="resume")` で確定させてください。並行性は同じ楽観的ロックを用い、`expected_revision` の不一致は最新リビジョンとともに拒否され、再読込と再試行に使えます。

### 待機——`taskflow(action="wait_all")` の flow 全体

`taskflow(action="wait_all", flow_id, poll_interval_seconds=0.5, session_id="")` は、**flow 全体**が停止するまで待ちます（既定は設定された最大 spawn 深度で DAG クリティカルパスから自動計算：各ステップの `step_timeout_seconds` または最大深度サブツリーバジェット＋ 30 秒オーバーヘッド、直列は加算・並列は最大；明示 timeout は深度 1 のみのクリティカルパス下限と既定の最大深度上限の間にクランプ；モデル向け schema は `timeout_seconds` を隠して破棄するためメインエージェントは短縮できません）：自動ディスパッチされる下流の各波と再試行置換を追跡し、ディスパッチ済みステップが残らなくなるか、flow が終端になるか、期限に達するまで続けます。ポーリング対象は*この* flow の `dispatched` ステップに記録された子セッション**だけ**なので、無関係なバックグラウンドの子が返却をブロックすることは決してありません。未知またはすでにクリーンアップされた run は確定済みとして扱われます（決してハングしません）。ポーリング間隔は `TASKFLOW_INFRA["wait_all_min_poll_interval_seconds"]`（0.05 秒）にクランプされます。タイムアウト時は部分レポートを返して再度 `wait_all` を呼ぶよう求めます；確定済みの子がまだ `dispatched` と表示される場合は、`taskflow(action="resume")` を呼べます。`auto: false` の READY step は手動確認チェックポイントです：自動ディスパッチは起動せず、レポートは明示的な dispatch のために `Manual dispatch checkpoint` として示します。リクエスタセッションのすべての子が確定したときにのみ発火する `sessions_yield` は、意図的に再利用していません。

### 楽観的ロック

すべての変更は `UPDATE … WHERE flow_id = ? AND expected_revision = ?` を通り、リビジョンを正確に 1 だけ進めます（`store_sqlite.py:393-406`）。一致する行がゼロなら競合です：

```python
# FlowConflictError メッセージ（store_sqlite.py:177）
"TaskFlow '<id>' revision conflict: expected_revision=2 but latest revision=3;
 re-read with taskflow_inspect(action="summary") and retry with expected_revision=3"
```

子が**すでに生成済み**なのに書き込みが競合に負けた場合、`update_flow_with_conflict_retry()`（`_shared.py:191`）が最新の flow を読み直し、`build_state` コールバックで状態を再構築し、`PERSIST_MAX_ATTEMPTS = 3` 回まで再試行します。flow が消滅もしくは終端になった場合、または再試行が尽きた場合は、生成済みのすべての `child_session_key` を列挙したエラーを返し、呼び出し側に**key で回収し、決して再ディスパッチしない**よう指示します。

## 🔁 ステップ再試行ポリシー

ステップは宣言的な `retry_policy` を持てるため、失敗した子はそのステップの最終結果として受け入れられる代わりに自動で再ディスパッチされます。ポリシー、カウンタ、置換子セッション key はすべて `state_json` 内にあり（スキーマ移行なし）、再試行ヘルパーは `agent/tools/taskflow/tools/_retry.py` にあります。

```python
# retry_policy on a step (stored by taskflow(action="run_task"))
{"max_retries": 2, "retry_delay_seconds": 30.0, "retry_on": ["timeout", "rate_limit"]}
```

| フィールド | 型 | 既定値 | 意味 |
| :--- | :--- | :--- | :--- |
| `max_retries` | 非負整数 | `0` | **再**ディスパッチの最大回数 |
| `retry_delay_seconds` | 非負数値 | `60.0`（`DEFAULT_RETRY_DELAY_SECONDS`） | 各再ディスパッチ前にスリープするバックオフ |
| `retry_on` | `list[str]` | `[]` | 再試行を引き起こす失敗タイプ；空なら分類されたすべての失敗 |

`validate_policy()`（`_retry.py:120`）は不正なポリシーを `taskflow(action="run_task")` の時点で拒否します——dict でないポリシー、負/非整数の `max_retries`、負/非数値の `retry_delay_seconds`、文字列リストでない `retry_on`——いずれもディスパッチや書き込みの前に `Error:` 文字列を返します。再開時、欠落/不正な保存済みポリシーは `None`（`normalize_policy`）へ退化し、呼び出しを失敗させる代わりに再試行なし動作へフォールバックします。

`retry_count`（ステップに保存、既定 `0`）は**再ディスパッチ**の回数を数え、最初のディスパッチは数えません：最初の子が動いている間は `0`、最初の置換子が生成されると `1`。`retry_count < max_retries` の間は再試行が許可されます（`retries_remaining`、`_retry.py:95`）。`apply_redispatch()`（`_retry.py:170`）はステップをその場で変更します——新しい `child_session_key`、`dispatched_at`、`status = dispatched`、そして増分された `retry_count`。

### 失敗の分類

`classify_failure(result)`（`_retry.py:56`）は**結果テキストのヒューリスティック**です。テキストを小文字化し、失敗語を含むが成功を表す言い回し（`_NEGATED_FAILURE_PHRASES`、例：`"no error"`、`"error-free"`）を剥がしたうえで、最初に一致した順序付きバケットを返します：

| 分類タイプ | トリガー部分文字列 |
| :--- | :--- |
| `timeout` | `timeout`、`timed out`、`time limit` |
| `rate_limit` | `rate limit`、`rate_limit`、`429`、`too many requests` |
| `error` | `error`、`failed`、`failure`、`exception`、`traceback`、`aborted`、`crashed` |

クリーンな結果は決して再試行しません。`retry_on` が非空なら一致する分類タイプのみ再試行し、空なら分類されたすべての失敗が再試行されます（`should_retry_failure`、`_retry.py:103`）。

### 2 つの自動再ディスパッチ経路

| 入口 | トリガー | 動作 |
| :--- | :--- | :--- |
| `taskflow(action="wait_all")` | ポーリング対象の子が結果なしで**死亡**確定 | `plan_settled_retries()` が予算の残る限り確定ステップごとに 1 回再ディスパッチし、尽きれば失敗ノート結果を付けて `done` にする |
| `taskflow(action="resume")` | 注入された結果テキストが `retry_on` に許容される**失敗**と分類される | 置換子を生成し、失敗結果を記録し、ステップを新しい子の上で `dispatched` のまま保つ |

- **`taskflow(action="wait_all")`** は各波の確定後に `_retry_settled_steps()`（`taskflow_wait_all.py:117`）を呼びます。ポリシーの無いステップは何のアクションも生みません（旧 flow はバイト単位で同一の出力を保ちます）；結果がすでに注入済みの子はそのままにされます。確定ステップごとに波ごとに 1 つの再試行決定が実行され——置換子が生成・記録され、同じ flow 全体待機ループが同一デッドライン内でそれをポーリングし続け、予算が尽きるまで続きます。ツール内にバックグラウンド再試行ループは存在しません。置換子は `persist_retry_actions()`（`_retry.py:254`）で永続化され、`update_flow_with_conflict_retry()` を介して計画を読み直したステップ一覧へ再適用するため、並行書き込みが生成済みの置換子を落とすことはありません。
- **`taskflow(action="resume")`** はステップを done にする前にそのポリシーを確認します（`taskflow_resume.py:122-144`）。再試行可能な失敗では `retry_delay_seconds` だけスリープして置換子を生成し、ステップは新しい子の上で `dispatched` のままです。置換子の生成自体が例外を投げた場合、ステップは失敗結果を付けて `done` のまま残り、応答にはその例外を名指しする `retry:` ノートが付きます。

### 枯渇と失敗ノート

`retry_count` が `max_retries` に達すると、`plan_settled_retries()` は再ディスパッチの代わりに `exhausted` アクションを発行します。ステップは `done` とされ、`retry_exhausted: True` を持つ失敗ノート結果が追記されます。これは `exhausted_note()` + `failure_result_record()` が生成します（`_retry.py:178-196`）：

```
retry budget exhausted: step step-4 child agent:main:session:... settled without a
result after 2 retry/retries (max_retries=2); marked done by taskflow(action="wait_all")
```

枯渇したステップには明示的な判断が必要です——失敗ノートを再開するか、flow を失敗させるか。`wait_all` と `resume` の両経路は resume の冪等契約を守ります：失敗ノートは `result_hash` を持つため、再配達された確定が二重に記録されることはありません。

## 🪙 トークン / コスト予算

`taskflow(action="budget")`（`taskflow_budget.py:10`）は照会と設定の両方を担います：

```python
@tool("taskflow_budget")
async def taskflow_budget(
    flow_id: str,
    action: str = "query",           # "query" | "set"
    token_budget: int | None = None,
    expected_revision: int | None = None,
) -> str
```

- **`query`** は `total_tokens`、`total_cost`、予算、残りトークン、そしてステータスを報告します：`total_tokens >= budget` なら `EXCEEDED`；使用量が `MODEL_PRICING["budget_warn_threshold"]`（0.80）以上なら `WARNING`；それ以外は `ok`。予算未設定の場合、割合は未設定として報告されます。
- **`set`** は正の整数 `token_budget` を要求し、終端 flow を拒否し、楽観的ロック経由で書き込みます（`expected_revision` を渡すと即座に失敗できます）。

呼び出し側が `token_usage` を渡すと、消費は `taskflow(action="resume")` で集計されます（`taskflow_resume.py:108-122`）：

```python
token_usage={"input_tokens": 1200, "output_tokens": 800, "model_name": "deepseek-chat"}
```

このツールは遅延インポート `from config.features import MODEL_PRICING` を行い、`MODEL_PRICING["model_pricing_per_m_tokens"]` でモデルを検索し（`_default` へフォールバック）、次を計算します：

```
total_tokens = existing_total_tokens + input_tokens + output_tokens
cost_delta   = input_tokens  * pricing["input"]  / 1_000_000
             + output_tokens * pricing["output"] / 1_000_000
total_cost   = round(existing_total_cost + cost_delta, 6)
```

`MODEL_PRICING` は `config/features/infra_side/model_pricing.py` にあります：

| モデル | 入力（USD / 100 万トークン） | 出力（USD / 100 万トークン） |
| :--- | :--- | :--- |
| `glm-5` | 0.5 | 1.5 |
| `deepseek-chat` | 0.14 | 0.28 |
| `kimi-latest` | 0.55 | 2.19 |
| `_default` | 0.5 | 1.5 |

`budget_warn_threshold` = `0.80`。

## ⏰ タスク締め切り

`taskflow(action="create")` は任意の `deadline_hours` を受け取ります（`taskflow_create.py:17`）：

```python
@tool("taskflow_create")
async def taskflow_create(
    flow_id: str,
    description: str = "",
    initial_state: dict | None = None,
    session_id: Annotated[str, InjectedState("session_id")] = "",
    deadline_hours: float | None = None,
) -> str
```

`deadline_hours` が正の場合、ツールは `deadline_ts = time.time() + deadline_hours * 3600` を `deadline_ts` 列に保存します。`taskflow_inspect(action="summary")` は締め切りを描画し、過ぎると `EXCEEDED` とマークします。実際の執行者はバックグラウンド **sweeper**（`agent/tools/subagent/registry/sweeper.py`）で、各スイープサイクルで `_expire_overdue_taskflows()` を実行します（`sweeper.py:123`）：

```python
overdue = await taskflow_store.get_overdue_flows(time.time())
for flow in overdue:
    state["failure_reason"] = "Deadline exceeded: " + time.strftime("%Y-%m-%d %H:%M", ...)
    update_flow(flow_id, flow["expected_revision"], state=state, status=TaskFlowStatus.FAILED.value)
```

期限切れの flow は `failed` とマークされます；すでに終端の flow はクエリから除外され、flow ごとの例外はログに記録されて握りつぶされるため、1 件の不正データがスイープ全体を中断させることはありません。

## ✅ 結果検証

ステップは自然言語の**受け入れ基準**を持て、両ツールが `validation_criteria` を受け取ります：

```python
# agent/tools/taskflow/tools/taskflow_run_task.py:40
async def taskflow_run_task(
    flow_id: str,
    task: str,
    label: str | None = None,
    expected_revision: int | None = None,
    depends_on: list[str] | None = None,
    validation_criteria: str | None = None,     # stored on the step
    retry_policy: dict | None = None,           # (see above)
    session_id: SessionId = "",
) -> str
```

`taskflow(action="run_task")` は空白除去後に非空の `validation_criteria` をステップへ保存します（`blocked` と `dispatched` の両書き込み経路）。再開時、基準を持つステップは CompletionJudge 判定を消費します（`run.completion.judge_verdict` / `judge_feedback`）：`done` は通過、`failed` は `COMPLETION_JUDGE["max_retries"]` まで再試行、欠落 / `continue` / `drifted` は `COMPLETION_JUDGE["on_judge_error"]` に従います。独立したステップ単位 LLM 判定器はもうありません。ゲートのスタック全体——失敗分類器、Tier 1 スキーマゲート、決定的 `verify_step_evidence` チェック、`step_outcome` の優先順位、そして `done` が実際に意味するもの——は[判定ゲート](../gates/README.ja.md)にまとめています。


## 📊 進捗レポート

`taskflow_inspect(action="progress")`（`taskflow_progress.py:22`）は、完了率、内訳、次のステップ、残り時間の推定を含む読み取り専用レポートです：

```python
@tool("taskflow_progress")
async def taskflow_progress(flow_id: str) -> str
```

出力形状：

```
Progress Report: <flow_id>
  Status: running
  Description: <先頭 80 文字>
  Completion: 3/5 steps (60%)
  Breakdown: done=3 · dispatched=1 · ready=0 · blocked=1
  Next steps:
    → [step-4] <タスク、先頭 60 文字>
    ⊘ [step-5] <タスク、先頭 60 文字>
  Est. remaining: ~12.5 minutes (based on 3 completed steps)
  Waiting on: <待機理由>               # flow が waiting のときのみ
  Results injected: 3                  # 結果が存在するときのみ
```

ステータスアイコンは `done=✓`、`dispatched=→`、`ready=○`、`blocked=⊘`（`taskflow_progress.py:14`）。推定は、少なくとも**2 つ**の `done` ステップが `dispatched_at` タイムスタンプを持つ場合にのみ生成されます；ディスパッチ時刻間の平均間隔を取り、残りステップ数を掛けます。ステップが無い flow は `Progress: flow_id=…, status=…` と `No steps registered yet.` を返します。

## 💤 アイドル検出

`taskflow(action="set_waiting")` で停めた flow は、子がクラッシュして再開されないままになることがあります。sweeper は `_scan_stale_waiting_taskflows()` でこれを検出します（`sweeper.py:154`）：

1. すべての `waiting` flow を読み込む。
2. `timeout_secs = TASKFLOW_INFRA["waiting_timeout_hours"] * 3600`（既定 24 時間）。
3. `set_at` を持つ待機ペイロードについて、`now - set_at <= timeout_secs` の間はスキップ。
4. `get_run_by_child_session_key(flow["child_session_key"])` + `is_live_unended_run(run)` で子の生存を確認。子がまだ生きていればスキップ；生存確認のインポート自体が失敗した場合は子を死亡とみなす。
5. それ以外の場合は `wait_json` に**非破壊マーカー**を刻む：`stale_detected_at` と `stale_child_session_key`。

アイドル検出が flow を**自動的に失敗させることは決してありません**——マーカーは助言的で、サイクルごとに更新されます。これとは独立に、`taskflow_inspect(action="summary")` は待機ステータスを描画し、待機が `TASKFLOW_INFRA["waiting_timeout_hours"]`（24 時間）を超えると `wait_status: STALE (waiting X.Xh, timeout=24h) — child session may have crashed; consider taskflow(action="resume") with a failure result or re-dispatch` を出力します（`taskflow_summary.py:67-90`）。

## 📋 セッションボードと分離

各セッションは自分のデータだけを見ます。`taskflow_inspect(action="summary")`、自動再開の読み取り、そして `taskflow_inspect(action="list")` もすべて `session_id` でスコープされ、ストアが SQL 層でフィルタします——他のセッションの flow は存在しない flow と区別できません（変更時は `FlowNotFoundError`、読み取り時は `None`）：

```python
# agent/tools/taskflow/tools/taskflow_list.py:85
@tool("taskflow_list")
async def taskflow_list(status_filter: str = "active", session_id: SessionId = "") -> str
```

| `status_filter` | 行 |
| :--- | :--- |
| `"active"`（既定） | このセッションの `running` + `waiting` |
| `"all"` | このセッションの flow（終端を含む） |
| その他の任意の値 | ステータスの完全一致（`running`、`waiting`、`done`、`failed`、`cancelled`） |

読み取り専用（`expected_revision` 不要）で、`store_sqlite.get_all_flows_sync(session_id, status_filter)` に支えられています。同期リーダーはイベントループを必要としない stdlib `sqlite3` パスを使い、行を `expected_revision DESC`（最近アクティブな順）で並べ、フェイルオープンです——初期化/読み取り失敗は `[]` を返します。`"active"` は `get_active_flows_sync(session_id)` へ委譲します。

描画されるボードは固定列のパディング済みテキスト表で、description は 40 文字、creator key は 16 文字に制限されます：

```
TaskFlow board (active): 2 flow(s)
flow_id | status  | description                              | steps | creator          | updated_at
--------+-..----+-..----------------------------------------+-..---+----------------+-..----------
flow-1  | running | Build the parser                         | 2/5   | agent:main:sess  | 2026-09-12 14:03:21
flow-2  | waiting | Wait for the upstream review              | 1/3   | agent:main:sess  | 2026-09-12 13:58:07
```

スキーマは `updated_at` REAL 列を持ちます（`update_flow` と `create_flow` が毎回刻みます）。`_last_activity_ts()` はこの時計を優先し、無ければ従来の活動スタンプの最大値——`wait.set_at`、各 `step.dispatched_at`、各 `result.injected_at`——にフォールバックし、UTC タイムスタンプとして描画します（どちらも無い flow は `-`）。空のレジストリは `No task flows found` を返します。

### セッション所有の 3 つの計画ツールファミリ

| ファミリ | セッション紐付け | ストア |
| :--- | :--- | :--- |
| **TaskFlow** | `task_flows.session_id` 列（今回の変更） | `agent/tools/taskflow/registry/store_sqlite.py` |
| **TodoList** | `session_id` がテーブルの主キー接頭辞——元からセッションスコープ | `agent/tools/todolist/registry/store_sqlite.py` |
| **Knowledge (retired)** | The model-facing `knowledge` tool and `build_knowledge_tools` are no longer registered; only internal `KnowledgeStore` audit/repair reads and writes remain. | `agent/tools/todolist/knowledge/identity.py` |

**サブエージェント境界。** TaskFlow は引き続き `build_taskflow_tools` が `metadata["scope"] = "main_only"` を付与します。`apply_tool_policy`（`agent/tools/subagent/spawn/inherited_tool_policy.py`）は `main_only` ツールを**最初に無条件で**落とします——allow/deny リストより先で、ORCHESTRATOR の解除でも上書きできません——したがって spawn された子エージェントが `taskflow_*` ツールを受け取ることは決してありません。`todo` は現在 `build_todolist_tools` が `scope=both` とタグ付けするためこのゲートを通り、ロールの許可リストに載っている子エージェント（または継承で得る `general`）が、子自身のセッションに紐づく todo リストを使えます。`memory`、`skill_manage`、`sessions_kill`、`sessions_steer` は引き続き `main_only` です。TaskFlow の表明は `tests/agent/tools/taskflow/test_taskflow_tools.py`、`todo` のポリシー通過は `tests/agent/tools/subagent/test_inherited_tool_policy.py` が固定します。

**セッション間拒否。** `taskflow(action="create")` で他セッションが使用中の `flow_id` に衝突した場合、存在だけを報告しリビジョンは漏らしません；他セッションの flow への変更は未知 id と同じ "not found" テキストを返します。読み取り/一覧/更新/パージ経路は `tests/agent/tools/taskflow/test_store_sqlite.py`、`test_taskflow_tools.py`、`test_dag_e2e.py`、`tests/server/service/test_session_cleanup_service.py` がカバーします。


