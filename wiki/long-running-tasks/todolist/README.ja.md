# TaskFlow 上の計画・規律レイヤー

[English](README.md) · [中文](README.zh.md) · [한국어](README.ko.md) · **日本語**

> セッションスコープの軽量な計画・規律レイヤーで、既存の TaskFlow システム上に構築されています。これは**タスクエンジンではなく**、**DAG ではなく**、**スケジューラを実装しません**。セッションレベルの計画は `todo` / `todo` で管理され（システムプロンプト注入により圧縮に対して免疫）、クロスセッションで永続的かつサブエージェントをディスパッチする実行は **TaskFlow** が担当します（`depends_on`、`blocked/ready/dispatched/done`、`taskflow(action="dispatch")`、`taskflow(action="wait_all")`）。2つのレイヤーは `flow_id` / `step_id` でリンクされ、単一の状態には唯一の権威ソースがあり、レイヤー間で複製されません。

---

## 目次

- [TaskFlow との関係](#taskflow-との関係)
- [設計哲学とコア原則](#設計哲学とコア原則)
- [アーキテクチャ概要](#アーキテクチャ概要)
- [データレイヤー](data/README.ja.md)
  - [計画ファイル (workspace/sessions/<session_id>/plans/*.md)](data/README.ja.md#計画ファイル-workspacesessionssession_idplansmd)
  - [Boulder 状態 (src/data/boulder.json)](data/README.ja.md#boulder-状態-srcdataboulderjson)
  - [エビデンス台帳](../gates/evidence-ledger/README.ja.md)
  - [registry.db — セッションレベル TODO ストレージ](data/README.ja.md#registrydb--セッションレベル-todo-ストレージ)
- [サービスレイヤー](#サービスレイヤー)
- [ツールレイヤー](#ツールレイヤー)
- [オーケストレーション実行レイヤー](#オーケストレーション実行レイヤー)
- [圧縮保護レイヤー](#圧縮保護レイヤー)
- [強制レイヤー E1–E7](enforcement/README.ja.md)
  - [E1: システムプロンプト強制 — orchestrator doctrine](enforcement/README.ja.md#e1-システムプロンプト強制--orchestrator-doctrine)
  - [E2: ツール説明強制 — フォーマット + 委譲ルール](enforcement/README.ja.md#e2-ツール説明強制--フォーマット--委譲ルール)
  - [E3: 継続強制器 — 事後クロージャのコア ★★](enforcement/README.ja.md#e3-継続強制器--事後クロージャのコア-)
  - [E4: 遷移バリア — 二重保険](enforcement/README.ja.md#e4-遷移バリア--二重保険)
  - [E5: 完了検証契約（プロンプトのみ。ランタイムゲートは completion drain） ★★](enforcement/README.ja.md#e5-完了検証契約-)
  - [E6: 委譲ルーティング ★](enforcement/README.ja.md#e6-委譲ルーティング-)
  - [E7: 意図認識とガイダンス — 事前トリガー ★★](enforcement/README.ja.md#e7-意図認識とガイダンス--事前トリガー-)
- [フロントエンド](#フロントエンド)

---

## TaskFlow との関係

### 2層の役割分担

| 次元             | セッション計画/チェックリスト                                    | 実行フロー（DAG）                                                                           |
| ---------------- | ---------------------------------------------------------------- | ------------------------------------------------------------------------------------------- |
| 所有者           | 計画・規律レイヤー（本文書）                                     | TaskFlow（既存システム）                                                                    |
| スコープ         | 単一セッション、軽量                                             | クロスセッション、永続的                                                                    |
| 状態             | todo の content/status/priority/category/delegation              | step の depends_on/status/child_session_key/results                                         |
| 永続化           | `registry.db`（`todos` テーブル）                                   | `registry.db`（`task_flows` テーブル）+ flow `state_json`                                                  |
| 注入方式         | live state から毎ターン生成する `todo_block` system-reminder（圧縮時にスナップショット + リセット） | ツール戻り値テキスト（`taskflow_inspect(action="summary")` で再読取）                                         |
| 主な責務         | 計画、可視性、規律強制（E1–E7）                                  | 依存関係充足、ブロック/アンロック、並行ディスパッチ、有界待機、結果注入                     |
| スケジューリング | なし                                                             | あり（`taskflow(action="run_task")` / `taskflow(action="dispatch")` / `taskflow(action="wait_all")` / `taskflow(action="resume")`） |

一言：**計画・規律レイヤーは「明確に考える、追跡する、完了させる」を担当し、TaskFlow は「実際に実行する、クロスセッション、依存関係を管理する」を担当します。**

### 境界：何がどこに存在するか

| 関心事                                 | 権威ソース            | 説明                                                           |
| -------------------------------------- | --------------------- | -------------------------------------------------------------- |
| todo が完了したか                      | `registry.db`            | `todo` のみが todo ステータスを変更可能                   |
| step が完了したか / 依存が充足したか   | TaskFlow `state_json` | `taskflow(action="resume")` のみが step を `done` にして後続をアンロック |
| 子セッションが実行中か                 | subagent registry     | `get_run_by_child_session_key` + `is_live_unended_run`         |
| 計画ファイルの進捗（チェックボックス） | `workspace/sessions/<session_id>/plans/*.md`     | orchestrator が `- [ ]` → `- [x]` に編集                       |
| 実行エビデンス                         | `src/data/registry.db` (`evidence_events` table)   | SQLite `EvidenceLedger`（共有、WAL、保持期間/パージ）          |
| アクティブワーク状態                   | `src/data/boulder.json`   | 計画のアクティベーション/復元                                  |

### 関連付け（唯一の真実のソース）

todo は TaskFlow を指す2つのオプションフィールドを保持できます：

- `flow_id`：リンクされた TaskFlow flow id。
- `step_id`：リンクされた TaskFlow step id（例：`step-2`）、その step の DAG ステータスを再読取するため。

**非ミラーリング原則**：todo レイヤーは `depends_on` をコピーせず、ウェーブを保存せず、step ステータスをキャッシュしません。DAG ステータスが必要な時は読み取り専用の `taskflow_inspect(action="summary", flow_id)` を呼び出し、`blocked/ready/dispatched/done` を UI/プロンプトにマッピングします。

---

## 設計哲学とコア原則

HTN（階層型タスクネットワーク）パラダイムを採用：計画ファイル → チェックボックス → 原子サブタスク → subagent worker への委譲 → 対抗的検証。

```
Plan (workspace/sessions/<session_id>/plans/*.md)
  └─ Wave 0: [Checkbox A] [Checkbox B]          ← 並行、依存なし
  └─ Wave 1: [Checkbox C] (depends on A, B)      ← Wave 0 完了待ち
  └─ Wave 2: [Final Verification Wave]            ← グローバル完了処理

各 Checkbox → 原子サブタスクに分解 → subagent worker に委譲
  └─ Worker が DoneClaim を返す
       └─ AdversarialVerify（独立検証）
            └─ FullyDone → チェックボックス完了
```

ここでの「ウェーブ」は**計画ファイル内の記述単位**であり、todolist のスケジューリングデータ構造ではありません。「次に何をディスパッチできるか」は TaskFlow の `depends_on` + `blocked/ready` ステータスで決定されます。

**歴史的ドクトリン**（`ulw-execute` スキル。2026-12-02 に `todolist` / `taskflow` スキルとともに廃止）：YOU ARE AN ORCHESTRATOR — NEVER THE IMPLEMENTER. コードを書かない、プロダクトファイルを編集しない、すべての実装単位をサブエージェントに委譲する。現在のステアリングはこれを強制しません：小規模で明確な変更はメインエージェントが直接実装でき、より速い/安全な場合に委譲します（`agent/middlewares/task_intent/core.py`）。操作契約はツール schema と `todo` の fan-out リマインダーが担います。

モデルの自覚に依存せず、7層の強制でクローズドループを形成します：

```
Before (message arrives)    During                     After
┌──────────┐  ┌────────────────────┐  ┌──────────────────────┐
│ E7 Intent │  │ E6 Delegation ★    │  │ E3 Continuation ★★  │
│ Recognizer│  │ #a fan-out         │  │ idle + incomplete    │
│ ★★       │  │ #b category route  │  │ todo + backoff +     │
│ before_   │  │ #c delegation cmd  │  │ stagnation + abort   │
│ model     │  │ #d barrier         │  │ + recovery mode      │
│ inject    │  └────────────────────┘  └──────────────────────┘
└──────────┘  ┌────────────────────┐  ┌──────────────────────┐
┌──────────┐  │ E1 System prompt   │  │ E5 completion verify │
│ E2 Tool  │  │ orchestrator       │  │ DoneClaim →          │
│ desc      │  │ doctrine           │  │ AdversarialVerify →  │
│ MANDATORY │  │ + hook notice      │  │ FullyDone             │
│ format    │  └────────────────────┘  └──────────────────────┘
└──────────┘                            ┌──────────────────────┐
                                          │ E4 Transition barrier│
                                          │ TaskFlow step status+│
                                          │ subagent alive → block│
                                          └──────────────────────┘
```

---

## アーキテクチャ概要

```
Layer 9  │ UI コンポーネント  │ ProgressFloat.vue (PrimeVue)、TaskFlow flow ごとにグループ化
Layer 8  │ フロントエンド状態  │ useTodoList.ts（モジュールレベルシングルトン）+ flow ごとにグループ化
Layer 7  │ リアルタイム通信    │ WS: todo_updated プッシュ + todo_refresh 再接続時再送
Layer 6  │ 圧縮保護 ★        │ DynamicReminderMiddleware が毎ターンの system-reminder として todos + boulder を注入
Layer 5  │ DAG 実行 ★        │ TaskFlow が提供: depends_on + blocked/ready/dispatched/done（本層は不実装）
Layer 4  │ オーケストレーション ★ │ plan → todos → taskflow ディスパッチ / sessions_spawn → verify   
Layer 3  │ ツール            │ todo + todo（DAG は taskflow_* ツールファミリーが実行）
Layer 2  │ サービス           │ TodoService（EvidenceLedger は `pub_base/` に移動して共有、DAG 状態クエリは TaskFlow に委譲）
Layer 1  │ データストレージ   │ registry.db (WAL, todos + evidence tables) + boulder.json + plans/*.md
─────────│──────────────────│
E1       │ システムプロンプト  │ AGENTS.md: MANDATORY orchestrator doctrine
E2       │ ツール説明          │ todo docstring フォーマットルール
E3       │ 継続強制 ★★       │ after_agent ミドルウェア: idle+未完了→自動継続（バックオフ/停滞/abort/リカバリ）
E4       │ 遷移バリア ★       │ TaskFlow step 未 done / subagent 実行中 → completed をブロック
E5       │ Completion Verify│ ドクトリンのみ: DoneClaim → AdversarialVerify → FullyDone（ランタイムゲート = 証跡 drain）
E6       │ 委譲ルーティング ★ │ #a fan-out + #b category ルート + #c 委譲コマンド + #d バリア
E7       │ 意図認識 ★★       │ before_model: arming(計画なし+タスク意図→注入) + plan-active(計画あり→reminder)
```

**Layer 5 の DAG 機能は本層では実装されていません** — TaskFlow（`agent/tools/taskflow/tools/*`）が提供します。本層は呼び出すだけで、再構築しません。

---

## サービスレイヤー

### TodoService

```python
class TodoService:
    @staticmethod
    async def update_todos(session_id: str, todos: list[dict]) -> list[dict]:
        validated = _validate_todos(todos)
        # E4：遷移バリア — TaskFlow step 未 done / subagent 実行中は completed をブロック
        for todo in validated:
            if todo["status"] == "completed":
                _assert_transition_allowed(todo)
        await store.replace_all(session_id, validated)
        latest = await store.get_todos(session_id)
        await _push_todo_update(session_id, latest)
        return latest

    @staticmethod
    async def get_flow_progress(session_id: str, flow_id: str) -> dict:
        """TaskFlow の DAG ステータスを todo ビューにマッピング（frontier を再計算しない）。
        DAG スケジューリングは TaskFlow が所有；本メソッドは読み取り専用の taskflow_summary を呼ぶだけ。"""
        from agent.tools.taskflow.tools.taskflow_summary import taskflow_summary
        linked = await store.get_todos_by_flow(session_id, flow_id)
        summary_text = await taskflow_summary.ainvoke({"flow_id": flow_id, "session_id": session_id})
        return {"todos": linked, "summary": summary_text}
```

### EvidenceLedger

`agent/tools/pub_base/evidence_ledger.py` は検証監査トレイルを支える SQLite ストア（`src/data/registry.db` (`evidence_events` table)、WAL）です：`append` + `read_all` がストレージ契約のすべてで、呼び出し側から見た行は不変のまま、保持期間が古い行を削除します。セッションスコープのビューは同じ共有 DB を読みます。`todolist/` から `pub_base/` に移され、todolist・TaskFlow・terminal・ファイルツールで共有されるため、todolist 専用の層ではありません。クラス API・書き込み側・行スキーマ・導出される古さのルール・要約を消費するゲートは[エビデンス台帳](../gates/evidence-ledger/README.ja.md)にまとめています。

### WS プッシュ

```python
async def _push_todo_update(session_id: str, todos: list[dict]) -> None:
    _sync_intent_anchor(session_id, todos)   # plan ended -> clear the anchor
    try:
        await broadcast_to_session(session_id, {
            "event": "todo_updated", "session_id": session_id,
            "content": {"todos": todos}
        }, ensure_ascii=False)
    except Exception as e:
        logger.warning("Failed to push todo_updated for session {}: {}", session_id, e)
```

`_push_todo_update` は**すべての** todo 書き込み（update/add/patch/remove/complete/cancel/reattach）の唯一の収束点であり、現在は**アンカーのライフサイクル**も担います。リストが空になるか、すべての todo が終端（`completed`/`cancelled`）になると、`_sync_intent_anchor` が `StateKey.PLAN_INTENT_ANCHOR` を消去し、完了した計画の意図が次のタスクに漏れるのを防ぎます。verify todo を含むいずれかの todo がアクティブな間はアンカーは保持されます。verify ドリフトゲート `plan_drifted`（[E4](enforcement/README.md#e4-transition-barrier--dual-insurance) 参照）はこの書き込み**前**に走るため、クリーンアップがゲートを解除することはありません。

---

## ツールレイヤー

### todo — 全量置換またはローカル変更

各 todo は安定した `todo_id` を持ち、system reminder と読み戻し JSON では `#N` として表示されます。`position` は表示順だけを決め、ローカル action は `todo_id` で対象を指定するため、挿入で id がずれません。

- `replace`（既定）：完全な `todos` リストを渡す。各行には新しい `todo_id` が割り当てられる。
- `patch`：`todo_id` + `content` / `status` / `priority` / `category` の任意項目。`flow_id` / `step_id` / `plan_ref` は保持される。
- `add`：`content`。`after_todo_id` を省略すると末尾に追加し、`#N` を渡すとその todo の直後に挿入する。
- `remove`：`todo_id`。
- `reattach`：`todo_id` + `flow_id`。既存 todo を孤児 flow の GC root に再バインドする。
- `list_orphans`：アクティブな todo root を持たないアクティブ flow を列挙する。

ツールは更新後の行/リストを JSON で返し、`todo_updated` を push する。存在しない id は現在の有効リスト（`#N` 付き）を返すので、モデルはそのまま再試行できる。

### todo — 明示的読み取り

```python
@tool("todo")
async def todo(session_id: Annotated[str, InjectedState("session_id")] = "") -> str:
    """Read the current todo list from database. Use when unsure of current state."""
    todos = await service.get_todos(session_id)
    return json.dumps(todos, ensure_ascii=False, indent=2) if todos else "No todos found."
```

### ツール登録（E2 注入ポイント）

```python
def build_todolist_tools() -> list[BaseTool]:
    for t in _TODOLIST_TOOLS:
        t.handle_tool_error = True
        t.metadata = {"scope": "both"}
        if t.name == "todo":
            # add/remove are not repeat-safe; the other actions are.
            t.metadata["idempotent_actions"] = (
                "replace", "patch", "reattach", "list_orphans", "read",
            )
    todo.description += _TODOWRITE_FORMAT_RULES  # E2 フォーマットルール
    return list(_TODOLIST_TOOLS)
```

`build_todolist_tools()` で todo の説明をオーバーライドし、MANDATORY フォーマットルールを注入：

- 各 todo タイトルは WHERE、WHY、HOW、EXPECTED RESULT をエンコード
- 原子粒度（1-3 ツール呼び出しで完了）
- 同時に1つの in_progress のみ
- subagent 返却前に completed をマークしない
- ローカル action（patch/add/remove）を優先し、replace は全量書き換え時のみ使う。

### SKILL.md

todolist をいつ使うか（3+ ステップの複雑な作業）、利用可能ツール、ステータス/優先度/委譲フィールド、DAG フィールド（TaskFlow に委譲）、ルール（ローカル action を優先し、全量書き換えのときだけ replace、同時に1つの in_progress、subagent 返却前に completed をマークしない）を定義します。

### knowledge — 廃止（レガシー計画アイデンティティストア）

`knowledge` ツール（`agent/tools/todolist/knowledge/`）は計画名ではなく**計画アイデンティティ**をキーとします。関連は 3 つのソース（`ownership.association_plan_refs()`）から取得します：セッションの `plan_ref` 状態キー、セッションの todo の `plan_ref`（SQL で `session_id` をフィルタ）、`src/data/boulder.json` のうち `plan_name` が一致し `session_ids` に当該セッションを含む work。`identity.resolve_plan_identity()` が名前を正規化された計画パスへ解決し、保存ディレクトリ `workspace/knowledge/plans/<plan_key>/` を導出します（`plan_key = sha1(リポジトリルート相対の計画パス)[:12]`）。各ディレクトリの `meta.json` に可読な `plan_name` / `plan_ref` を記録します。結果：

- 計画ファイルが異なる同名計画は**物理的に隔離**され——各自の key ディレクトリへ書き込み、相互に上書きしません；
- boulder `session_ids` で**1 つの計画ファイル**を共有する全セッションは同じパスに解決されるため、**複数セッションの協業は維持**されます（1 ディレクトリを共有）；
- 計画ファイルが解決できないセッションはフォールバックアイデンティティ `session-<sha1(session_id)[:8]>` に書き込みます——全 id ハッシュにより先頭 8 文字が同じセッション id も互いに隔離されます；
- 名前が複数パスに一致する場合はセッション自身の `plan_ref` を優先；それでも曖昧な場合（自セッションのフォールバック名でない）は診断可能なエラーで拒否し、別の場所へ黙って書き込みません。

`list` は関連付けられた計画のみ（可読名 + key）を返し、`read` / `write` の他セッション・曖昧計画へのアクセスは拒否されます（沈黙の空結果にはしません）。レガシーの名前キー・ディレクトリ `workspace/knowledge/plans/<plan-name>/` は key ディレクトリが現れるまで読み取り可能；書き込みは常に key ディレクトリへ。`clear_session` はセッション私有のアイデンティティディレクトリを削除し、boulder `session_ids` で他セッションと共有された計画は保持します；レガシー・ディレクトリは決して削除しません。boulder ファイルの欠落/破損、空の `session_id`、未知の計画はいずれも安全に拒否されます——例外もクロスセッション読み取りもありません。

歴史的実装は `KnowledgeStore` と `plan_key = sha1(repo-relative plan path)[:12]` を使います。

---

## オーケストレーション実行レイヤー

### 5フェーズフロー

```
Phase 1: 計画の選択 → src/data/boulder.json を読取、workspace/sessions/<session_id>/plans/*.md をリスト、マッチまたは復元
Phase 2: Boulder 状態の作成/更新 → boulder.json に書き込み、フェーズ/タスクを todos として登録
Phase 3: 次のチェックボックスを実行（スケジューリングはすべて TaskFlow に委譲）
  → 最初の未チェックの checkbox を見つける
  → 原子サブタスクに分解
  → taskflow(action="run_task", flow_id, task, depends_on=[...]) で登録
  → blocked はディスパッチしない；ready は taskflow(action="dispatch") で一括ディスパッチ
  → taskflow(action="wait_all") でフロー全体の完了または停止を待つ（自動 resume が結果注入と後続アンロックを行う）
  → DELEGATE EVERYTHING via delegation router (E6)
Phase 4: 検証とエビデンス記録 → 5 gates → `src/data/registry.db` (`evidence_events` table)
Phase 5: 進捗マーク → checkbox - [ ] → - [x]、継続するか尋ねない
```

### 計画 → TaskFlow のマッピング

1. `taskflow(action="create", flow_id, description, initial_state)` — flow 作成。
2. `taskflow(action="run_task", flow_id, task, depends_on=[...])` — step 登録：依存なし → `dispatched`；依存未充足 → `blocked`（ディスパッチしない）；未知の依存 id → エラー、状態変更なし。
3. `taskflow(action="resume", flow_id, child_session_key, result)` — 結果注入：step が `done` になり、`blocked` 依存が `ready` にアンロック。`auto_dispatch=True`（既定）は ready 集合全体を即座にディスパッチします。`auto_dispatch=False` ならアンロックのみです。
4. `taskflow(action="dispatch", flow_id, step_ids)` — ready step の明示的な再試行ディスパッチ（通常の ready は自動ディスパッチされます）。
5. `taskflow(action="wait_all", flow_id, timeout, poll_interval)` — フロー全体の完了または停止を待機（自動ディスパッチ波を追跡）。
6. `taskflow(action="finish", flow_id, summary)` — 完了；`taskflow_inspect(action="summary")` でいつでも再読取可能。

### step 状態機械（TaskFlow 権威定義）

```
blocked（依存がすべて done ではない；run_task は登録のみ、spawn なし）
  → ready（依存充足、ディスパッチ待ち；taskflow(action="resume") でアンロック）
  → dispatched（detached 子セッション spawn、child_session_key 永続化）
  → done（taskflow(action="resume") で結果注入済み）
```

### HTN → TaskFlow 機能マッピング

| 計画レイヤー概念（HTN）    | TaskFlow 機能                                                               |
| -------------------------- | --------------------------------------------------------------------------- |
| チェックボックス間の依存   | step の `depends_on`（step-id リスト）                                      |
| ウェーブ                   | 明示的なウェーブなし；`ready` ステータス = "現在のウェーブ"                 |
| ノードステータス           | `status ∈ {blocked, ready, dispatched, done}`（`state_json` 内）            |
| Frontier（実行可能項目）   | `ready` ステータス；plan/resume/replan/update_steps 後に自動ディスパッチ、手動 dispatch は `deps_satisfied` を検証 |
| 依存未充足時のブロック     | `taskflow(action="run_task", ..., depends_on=[...])` は `blocked` で登録、spawn なし  |
| 完了による後続のアンロック | `taskflow(action="resume")` が step を `done` に + `unlock_dependents`                |
| 並行ディスパッチ           | plan/resume/replan/update_steps が ready 波を自動ディスパッチ（`taskflow(action="dispatch")` は再試行・明示的停止用） |
| 並行子セッションの待機     | `taskflow(action="wait_all", ...)` でフロー全体の有界待機                              |
| DAG ステータスの再読取     | `taskflow_inspect(action="summary", flow_id)` で各 step の status/depends_on + カウントを表示 |

### 並行デリバリーチャネル決定

| トポロジー                      | 条件                            | 戦略                                              |
| ------------------------------- | ------------------------------- | ------------------------------------------------- |
| 独立チャネル → 並行 workers     | 分離ファイル、共有契約なし      | 一括並行 spawn burst（自動ディスパッチされる ready 波）       |
| 順序依存チャネル → ウェーブ直列 | C が A と B の完了を必要        | 前提 step の `done` 後、`depends_on` + `resume` アンロックで実行 |
| 重複チャネル → team             | 同じモジュール/契約、並行が高速 | 直列化または手動調整                              |

---

## 圧縮保護レイヤー

現在の todos + boulder 状態はキャッシュ対象の system prompt に焼き込まず、`DynamicReminderMiddleware` が毎ターン `todo_block` / `boulder` system-reminder として注入します。圧縮時には live スナップショットを記録して reminder catalog のハッシュ状態をリセットするため、次のターンは古いブロックを再生せず SQLite から再アンカーします。

### 注入コンテンツ

| Block                      | データソース      | コンテキストコスト | 説明                                                      |
| -------------------------- | ----------------- | ------------------ | --------------------------------------------------------- |
| `_build_todo_block()`      | registry.db + `StateKey.PLAN_INTENT_ANCHOR` | ~10行 | インテントアンカー（承認済みの場合）+ 現在の todo リスト + ステータス + TaskFlow flow/step 関連 |
| `_build_boulder_block()`   | src/data/boulder.json | ~5行               | アクティブワーク状態                                      |
| `_build_knowledge_block()` (retired) | workspace/knowledge/plans/&lt;plan_key&gt;/ | — | Model-facing knowledge block is no longer injected |

### 実装

```python
def _build_todo_block(session_id: str) -> str:
    todos = _read_todos_sync(session_id)
    if not todos:
        return ""
    # The approved plan's INTENT rides with the working plan; guarded so a
    # broken anchor can never drop the todo list itself.
    anchor_text = ""
    try:
        anchor = read_intent_anchor(session_id)   # workspace.intent_anchor_view
        if anchor:
            anchor_text = format_intent_anchor(anchor)
    except Exception as error:
        logger.debug("prompt builder: intent anchor read failed ({})", error)
    lines = ["## Current Todo List"]
    if anchor_text:
        lines.append(anchor_text)                  # Goal / Must-have / Must-NOT-have / Accept
        lines.append("")
    for todo in todos:
        icon = _TODO_ICONS.get(todo.get("status", ""), "○")
        tag_parts = [todo.get("category") or "quick"]
        delegation = todo.get("delegation")
        if delegation and delegation != "self":
            tag_parts.append(delegation)
        if todo.get("flow_id"):
            tag_parts.append(f"flow:{todo['flow_id']}")
        if todo.get("step_id"):
            tag_parts.append(todo["step_id"])
        tag = f"({', '.join(tag_parts)})"
        todo_id = todo.get("todo_id")
        id_prefix = f"#{todo_id} " if todo_id else ""
        lines.append(f"- [{icon}] {id_prefix}{tag} {todo['content']} ({todo.get('priority') or 'medium'})")
        notes = str(todo.get("notes") or "").strip()
        if notes:
            lines.append(f"  notes: {notes[:300]}")
    lines.append(
        "Your todo list is tracked by the continuation system. "
        "Incomplete todos will trigger automatic continuation."
    )
    lines.append(
        "Completion is verified by the completion verification contract — unverified claims will be rejected."
    )
    return "\n".join(lines)
```

インテントアンカーは**1 ブロック**として描画され（ブロック全体でハッシュ重複排除、todo 単位ではない）、システムプロンプトには含まれず（プレフィックスキャッシュ安全）、圧縮後に再注入されます（reminder catalog のハッシュ状態がリセットされるため）。これを検査する verify ゲートは [E4](enforcement/README.md#e4-transition-barrier--dual-insurance)、計画モード側は [計画モード §インテントアンカー](../../plan-mode/README.ja.md#インテントアンカー--承認された計画の意図をファイルではなく保持する) を参照してください。

### omo の5層防御より軽量な理由

| omo の5層                           | 本アプローチ                                            |
| ----------------------------------- | ------------------------------------------------------- |
| Prune 保護リスト                    | 不要（todos はシステムプロンプト内）                    |
| 圧縮前スナップショット + 圧縮後復元 | reminder catalog が担当（`build_reminder_snapshot` + `reset_session`）、system prompt ではない |
| 8セグメント圧縮コンテキスト注入     | 不要（todos は会話履歴にない）                          |
| 60s 圧縮保護ウィンドウ              | 不要（保護すべき継続注入器がない）                      |
| 継続強制器                          | 必要、after_agent ミドルウェアに簡略化（E3）            |
| 知識サマリー注入                    | 新規 `_build_knowledge_block()`（約25行）               |
| **合計 ~600+ 行**                   | **~65行（プロンプト注入）+ ~130行（継続ミドルウェア）** |

---

## フロントエンド

### フロントエンド状態レイヤー (useTodoList.ts)

モジュールレベルシングルトン、WebSocket 駆動、TaskFlow flow ごとにグループ化：

```typescript
interface Todo {
  content: string;
  status: "pending" | "in_progress" | "completed" | "cancelled";
  priority: "high" | "medium" | "low";
  category?: "quick" | "deep" | "ultrabrain" | "visual" | "git" | "writing";
  delegation?: "self" | "subagent";
  flow_id?: string | null;
  step_id?: string | null;
  taskflow_status?: "blocked" | "ready" | "dispatched" | "done" | null;
}
```

WS イベント：`todo_updated`（変更時プッシュ）+ `todo_refresh`（再接続時再送）。

### UI コンポーネント（ProgressFloat.vue）

- **ProgressFloat.vue**：チャット内の計画フロート——`flow_id` ごとにグループ化した TODO と TaskFlow のフラットなステップ一覧、既定ではピルに折りたたみ。展開ヘッダーから**タスクボード**（`TaskFlowBoardPanel.vue`、セッション単位の右サイドバータブ）を開くと、各フローのステップが状態ごとのレーンに並びます。計画を表示するもう一つの面はこれだけです（入力欄上部の dock は設計どおり削除）。

### WS メッセージ形式

```json
{
  "event": "todo_updated",
  "session_id": "xxx",
  "content": {
    "todos": [
      {
        "content": "Implement login",
        "status": "completed",
        "priority": "high",
        "flow_id": "login-flow",
        "step_id": "step-1",
        "taskflow_status": "done"
      }
    ]
  }
}
```

`taskflow_status` は `taskflow_inspect(action="summary", flow_id)` で再読取した step ステータスであり、フロントエンドはウェーブ/依存を再計算しません。
