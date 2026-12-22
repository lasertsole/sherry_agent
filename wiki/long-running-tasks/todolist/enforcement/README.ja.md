# 🛡️ TodoList 強制レイヤー — E1–E7 とオーケストレーター規律

[English](README.md) · [中文](README.zh.md) · [한국어](README.ko.md) · **日本語**

> [TodoList](../README.ja.md) の一部：オーケストレーターに計画・委譲・検証・誠実さを強制する 7 層（E1–E7）。

---

## 強制レイヤー E1–E7

### E1: システムプロンプト強制 — orchestrator doctrine

`AGENTS.md` に追加。ゼロコード、純テキスト：

```markdown
## Task Management & Orchestration (CRITICAL)

### Orchestrator Doctrine (MANDATORY)

YOU ARE AN ORCHESTRATOR — NEVER THE IMPLEMENTER.

- You DO NOT write code. You DO NOT edit product files.
- EVERY unit of implementation MUST be delegated to a spawned subagent.

### When to Create Todos (MANDATORY)

- Multi-step task (2+ steps) → ALWAYS create todos first
- Uncertain scope → ALWAYS (todos clarify thinking)

### Workflow (NON-NEGOTIABLE)

1. IMMEDIATELY on receiving request: todo to plan atomic steps.
2. For each checkbox: decompose into atomic sub-tasks for ONE worker.
3. DELEGATE every sub-task via task tool — route by category.
4. Before starting each step: Mark in_progress (only ONE at a time)
5. After subagent returns: verify via acceptance criteria, then mark completed.

### Transition Barrier (CRITICAL)

- Do NOT mark a todo as completed while its subagent is still running
- Do NOT mark a TaskFlow-linked todo completed while its step is not `done`

### Completion Verification Contract

- DoneClaim → AdversarialVerify → FullyDone
- If verification fails, the task is NOT done — re-dispatch or fix.

**FAILURE TO FOLLOW ORCHESTRATOR DOCTRINE = INCOMPLETE WORK.**
```

### E2: ツール説明強制 — フォーマット + 委譲ルール

`build_todolist_tools()` で todo の説明をオーバーライドし、MANDATORY フォーマットルールを注入：タイトルに WHERE/WHY/HOW/RESULT をエンコード、原子粒度、同時に1つの in_progress のみ、subagent 返却前に completed マークしない。ローカル action（patch/add/remove）を優先し、replace は全量書き換え時のみ使う。

### E3: 継続強制器 — 事後クロージャのコア ★★

turn 終了後に未完了 todo があれば、システムが自動的に継続メッセージを注入して LLM を引き戻します。モデルの自覚に依存しません。

**主要定数**：`_MAX_STAGNATION = 3`（連続3回変化なし → 停止）、`_BASE_COOLDOWN_S = 2.0`（基本バックオフ）、`_MAX_COOLDOWN_S = 60.0`（最大バックオフ）、`_FAILURE_RESET_WINDOW_S = 300`（5分間失敗なし → リセット）、`_MAX_RECOVERY_ATTEMPTS = 2`（リカバリモード上限）、`_MAX_CONTINUATION_TURNS = TODOLIST_INFRA["max_continuation_turns"]`（15）——連続継続 turn の上限 → 最後の停止指令を1回注入してから沈黙。

**ワークフロー**：

```
turn ends (no tool_call, agent loop exits)
  → Summarization.aafter_agent (reset reminder hashes; live todo block rebuilt next turn)
  → TodoContinuationEnforcer.aafter_agent
      → is_abort_error? → skip
      → a turn the gate did not inject (user message / subagent completion)?
        → reset the continuation budget
      → incomplete plan? → no → reset() (+ the skill-review fork)
      → budget spent (latched)? → silent, wait for a user message
      → continuation turns >= 15? → STOP_PROMPT + latch → return
      → get_todos_sync(session_id) → filter incomplete
      → check_stagnation: snapshot compare, N consecutive no-change?
          → should_enter_recovery? → RECOVERY_PROMPT
          → else: stop continuation
      → is_in_cooldown? → skip
      → build continuation prompt (full todo status + flow/step)
      → maybe_trigger_auto_turn(session_key, prompt)
          → detect_state()
              → idle? → fire-and-forget
              → busy(ws_task/answering)? → the ENDING TURN's own stream is still
                draining (this hook runs inside it): wait up to
                TODOLIST_INFRA["continuation_self_idle_wait_s"] (30 s) for it to
                finish, then fire
              → busy(hitl_pending/auto_turn_inflight)? → refused, dropped
                (a continuation fired from inside an auto-turn instead chains
                 behind that in-flight task via _AUTO_TURN_CTX)
      → user message inside that wait → still busy at the cap → drop → reset()
```

**継続バジェット**：`mark_injected`——すべての指令が trigger に受理された後に必ず通る唯一の点——はその turn もカウントするため、このカウンタは実際に配信された連続継続 turn 数そのものです（trigger に拒否された指令はカウントされず、次の turn 終了時に再試行されます。リカバリ指令もカウント対象です）。15 に達すると、強制器は最後の `[SYSTEM DIRECTIVE: CONTINUATION BUDGET EXHAUSTED]` 指令を送り、セッションをラッチして、この強制器自身が注入していない turn——実際のユーザーメッセージ、または subagent 完了通知（新しいイベントであり継続ではない）——がカウンタとラッチをリセットするまで沈黙します。この上限は停滞検出が見逃す形（モデルが毎回わずかに計画を編集し——ステータスを1つ変え、step を1つ追加し——スナップショットを動かし続けるため streak が発火しない）をカバーします。実行中の auto-turn 内から発火した継続は `already_pending` を返す代わりに `_AUTO_TURN_CTX` でその実行中タスクの後ろに連結されるため、締めくくり指令は失われません。

**最終検証リマインダー**：計画が完了したとき（未完了 todo も開いている flow もない）、ゲートは計画を完了扱いにする前に 1 回の自動 turn で自己検証プロンプトを送る。diff を読み直し、テスト / 型チェック / lint を実際に実行し、ユーザー向けの変更は起動して確認する。これは**ゲートではなくプロンプト**で、証拠を検査せずブロックもしない。スロットルは完了した計画の fingerprint をキーにするため、計画を拡張すれば新しいリマインダーが届く。配信が拒否された場合は再試行する。TaskFlow のセッションはスキップする（flow の finish ゲートが検証を担う）。自動 turn チャネルが**存在しない**場合（headless 実行、eval ハーネス）は拒否とはみなさない——そこではリマインダーは決して届かないため、ゲートは完了済み計画を届かないプロンプトの後ろに取り残さず、スキル抽出へ進む。

**ファイル**：`stagnation_tracker.py`（~190 行）+ `todo_continuation/core.py`（~545 行）+ `agent/core.py`（~2 行登録）。

### E4: 遷移バリア — 二重保険

**プロンプトレベル**（E1 AGENTS.md）：subagent 実行中 / TaskFlow step 未完了時に completed をマークしない。

**コードレベルハードブロック**（`service.py`）、2つのソース、どちらも todolist 内にスケジューラを構築しない：

1. **TaskFlow step ステータス**：todo が `flow_id`/`step_id` に関連 → `done` のみ `completed` を許可。`blocked`/`ready`/`dispatched` はすべてブロック。
2. **subagent registry liveness**：todo が `subagent_id` に関連 → `get_run_by_child_session_key` + `is_live_unended_run` で子セッションが実行中か判定。

```python
for todo in validated:
    if todo["status"] != "completed":
        continue
    # ソース1：TaskFlow step ステータス
    flow_id, step_id = todo.get("flow_id"), todo.get("step_id")
    if flow_id and step_id:
        step_status = _read_taskflow_status(flow_id, step_id)
        if step_status is not None and step_status != "done":
            raise TodoStoreError(
                f"Cannot mark todo completed: TaskFlow step {step_id} is '{step_status}'. "
                "Call taskflow(action='wait_all') to wait for the whole flow to finish/stop first."
            )
    # ソース2：subagent liveness
    if todo.get("subagent_id") and _is_subagent_running(todo["subagent_id"]):
        raise TodoStoreError(
            f"Cannot mark todo completed: subagent {todo['subagent_id']} is still running."
        )
```

**verify todo 契約 + インテントドリフトゲート**（システム所有の `[VERIFY]` todo、MAIN エージェントのみ）。空でない計画には末尾に 1 つの verify todo だけが付与されます。完了には全 work todo の終端、Phase 1 のシステム事実照合（handoff と evidence ledger の対照）成功、計画未ドリフトが必要です。検証は呼び出し側が行い（reviewer サブエージェントは起動せず）、`intent_match` / `intent_deviations` を報告し、逸脱した todo を証拠と修正提案付きで再オープンします。OK 以外の結末で終わった実行（`budget_exhausted` / `timeout` / `killed` / `error`）は finished ではなく **failed** として扱われます——レポートは部分的なもので、継続プロンプトがそう明示し、その実行の上で verify を完了してもスキル抽出は解錠されません（outcome や run が見つからない場合は fail-open）。

このゲートで `dirty_paths(...)` が変更済みパスを報告すると、`_assert_transition_allowed`
は Gate C の読み取り専用ツール面を使い、有界な `fork_agent(mode="light")` を
`TODOLIST_INFRA["verify_fork_max_turns"] = 30` 輪で追加実行します。fork 例外や
明確でない verdict は fail-open です。明示的な `VERIFY_FAIL` は `failed_todos`
に挙げられた todo だけを再オープンし、verify は pending のままです。変更が
なければ呼び出し側のプロンプト級セルフチェックは変わりません。

`_assert_transition_allowed` のマシンゲートは verify todo 完了**前**に `plan_drifted()` を走らせます。計画ファイルがアンカー書き込み時のリビジョンにハッシュ一致していなければ完了を拒否し、replan を要求します。アンカー自体は毎ターンの todo リマインダーに搭載され（システムプロンプトにはない）、todo リストが消えると `_push_todo_update` が消去するため、古い意図が次のタスクに漏れません。[計画モード §インテントアンカー](../../../plan-mode/README.ja.md#インテントアンカー--承認された計画の意図をファイルではなく保持する) を参照。

### E5: 完了検証契約 ★★

三段階完了検証で「虚偽完了」に対する最終防線：

ランタイムゲートは `SubagentCompletionDrainMiddleware` で、`[GATE] Completion blocked: verification evidence missing or failing` を注入します。

```
Worker 返却 → DoneClaim → AdversarialVerify（5 gates）→ FullyDone / NOT done
  Gate 1: Plan reread（計画再読取、验收基準確認）
  Gate 2: Automated verification（検証コマンド実行）
  Gate 3: Manual QA（人工または agent が確認）
  Gate 4: Adversarial QA（stale state / dirty worktree / leftover resources チェック）
  Gate 5: Cleanup（一時リソースのクリーンアップ）
```

**実装**：`verifier.py` は存在しません。これはプロンプト上の教条であり、ランタイムゲートは `SubagentCompletionDrainMiddleware`（`subagent_completion_drain/core.py` 拡張、subagent 完了後に検証リマインダーを追記）です。

### E6: 委譲ルーティング ★

**ライフサイクル**：

```
LLM creates todo (with category + delegation fields)
  → #a fan-out reminder (first time per session)
  → #b category tells LLM which subagent type to spawn
  → #c AGENTS.md guides how to delegate
  → Dependent steps: taskflow(action="run_task", depends_on=[...]) → blocked or dispatched
  → Ready steps: taskflow(action="dispatch", flow_id, step_ids) → get child_session_key
  → LLM updates todo's subagent_id + flow_id/step_id
  → #d-prompt: "Do NOT mark done before step done / subagent returned"
  → #d-code: update_todos() checks step status + is_live_unended_run() → hard block
  → taskflow(action="wait_all") waits for the whole flow to stop → auto-resume injects results → E5 completion verification → LLM marks completed
```

**Category ルーティング表**（旧 `ulw-execute` スキルが教えていたもの。同じルーティングは現在 `todo` の `_FANOUT_REMINDER` と `delegation` フィールドの説明が担います）：

| Category     | ルート先                         | 説明                                   |
| ------------ | -------------------------------- | -------------------------------------- |
| `quick`      | subagent spawn (default model)   | 機械的、単一ファイル、ボイラープレート |
| `deep`       | subagent spawn (reasoning model) | 複雑なデバッグ、研究集約型             |
| `ultrabrain` | subagent spawn (最強 model)      | 真に困難な論理問題                     |
| `visual`     | subagent spawn                   | フロントエンド、UI/UX                  |
| `git`        | subagent spawn                   | git 操作                               |
| `writing`    | subagent spawn                   | ドキュメント                           |

### E7: 意図認識とガイダンス — 事前トリガー ★★

デュアルモード設計で「モデルが自発的に計画ツールを呼ばない」問題を解決：

| シナリオ                            | モード     | 挙動                                         |
| ----------------------------------- | ---------- | -------------------------------------------- |
| 初回タスクリクエスト、計画なし      | E7a        | 完全なガイダンスプロンプトを注入             |
| arm 済み + 新規タスクリクエスト     | E7a 軽量   | 短いリマインダーを注入                       |
| アクティブ計画 + ユーザーメッセージ | E7b        | plan-active reminder を追加                  |
| アクティブ計画 + turn 終了          | (E3)       | E7 は不干渉                                  |
| 非タスク（質問/雑談）               | スキップ   | 注入しない                                   |
| 圧縮後 + 新規タスク                 | E7a 再 arm | armed フラグをクリア、完全ガイダンスを再注入 |

**意図検出**：軽量ヒューリスティック、LLM 呼び出しなし（ゼロ遅延、ゼロコスト）— 質問パターン → 非タスク、雑談パターン → 非タスク、タスクキーワード → タスク、長文（>100文字）非質問 → タスクの可能性。

**ループ防止設計**：E7b が E7a より優先、E7a はセッション毎1回（`_armed_sessions` Set。armed 済みなら短いリマインダーのみ）、E7b は `before_model` のみで動作（E3 の `after_agent` 継続は E7b をトリガーしません）、`_is_system_directive()` でシステム注入メッセージをフィルタ（E7 注入は `metadata={"origin":"task_intent","internal":true}` を持ち、ストアとフィルタが内部メッセージとして正しく識別し、実ユーザー要求とは決して扱わず、セッションタイトルやユーザー要求抽出にも入りません）、E3 はバックオフ冷却あり、圧縮後に re-arm。

**ファイル**：`agent/middlewares/task_intent/core.py`（~160 行）+ `agent/core.py`（~2 行登録）。
