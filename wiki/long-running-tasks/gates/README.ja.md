# 🚦 判定ゲート — ステップ／フローが「完了」と言えるのは誰の判定か

[English](README.md) · [中文](README.zh.md) · [한국어](README.ko.md) · **日本語**

> [長時間タスク](../README.ja.md)の一部：「結果が返ってきた」から「このステップ／フローは完了」までのすべてのゲート — 呼び出し側が宣言する結末、Tier 1 スキーマゲート、失敗分類器、CompletionJudge（廃止されたステップ判定器を置き換える統一完了ゲート）、`taskflow(action="finish")` の dag_completeness / unresolved_steps / evidence_reconciliation / evidence_reconciliation Phase 2 — と、それらの優先順位。

申告は事実ではありません。子サブエージェントが「完了しました」と言っても、意味があるかどうかを決めるのはエンジンです。境界ごとに二つのレベルで判定します：

| レベル | 問い | ゲート |
| :--- | :--- | :--- |
| **ステップ**（`taskflow(action="resume")`） | この結果は呼び出し側の要求を満たしたか？ | 宣言された `step_outcome` → Tier 1 スキーマ → 失敗分類器 → Tier 2 CompletionJudge |
| **フロー**（`taskflow(action="finish")`） | この DAG は本当に完成したか？ | A DAG 完全性 → B 未解決ステップ → C エビデンス → E 目標判定 |

**ソースコード:** `agent/tools/taskflow/tools/taskflow_resume.py`、`agent/tools/taskflow/tools/taskflow_finish.py`、`agent/tools/taskflow/tools/_retry.py`、`agent/tools/subagent/spawn/completion_judge.py`、`agent/tools/taskflow/evidence_collector.py`、`config/features/agent_side/completion_judge.py`、`config/features/agent_side/evidence_reconciliation.py`。以下の定数・判定・拒否文言はすべてこのコードに対して検証済みです。

## 優先順位（覚えるべき唯一の規則）

**呼び出し側が宣言した結末はすべてのゲートに優先し、それ以外に他のゲートを短絡するものはありません。** `step_outcome` は呼び出し側が実行の終わり方を述べる手段です — `failure` はステップを `failed` にして判定器を完全に飛ばし、`skipped` は `skipped` にし（依存先は `skipped` へ連鎖）、`success` / `partial` は結果に記録したうえでゲートは通常どおり走ります。未知の値は状態変更の前に拒否されます。以下はすべて、呼び出し側が何も宣言しなかった場合の話です。

## ステップレベル（`taskflow(action="resume")`）

### 0. 失敗検出 — そもそもこれは失敗なのか？

Tier 1 スキーマ検証が**先に走り**（下記参照）、`schema_validated` を産出します。その結果は失敗分類器が消費する二つの信号の一つです — もう一つは結果テキスト：

- **構造。** `schema_validated=false`（Tier 1 の出力）はテキスト分類が見られない失敗で、ここで再ディスパッチされます — **判定呼び出しの前**なので、壊れた形が判定トークンを消費することはありません。
- **結果テキスト。** `classify_failure`（`_retry.py`）はパターン表に対する小文字の部分文字列走査で、否定された言い回しを事前に除去します（`cannot connect` を接続失敗と読んではいけません）。パターン表にない言い回しの失敗は捕捉されません — 分類器はヒューリスティックであり判定ではありません。

`retry_policy` を持つステップは、分類された失敗を決着させずに代替の子サブエージェントへ再ディスパッチします（ポリシーの予算が続く限り）。`taskflow(action="wait_all")` はテキストを返さなかった死んだ子を分類できないため、予算が残っている限り必ず一つ消費します。ポリシー未設定＝失敗を記録してステップは確定します（呼び出し側が別段の指示をしていなければ `failed`）。

### Tier 1 — 構造（無料）

ステップが `response_schema` を宣言している場合、結果はパースされ（呼び出し側が `structured_result` を渡したならそれ、なければ結果テキスト）、そのスキーマで検証されます（`validate_structured_output`）：

- **不一致**はエラーとともに `schema_validated=false` として記録され、失敗として扱われ、リトライ種別は `schema_error` です — 判定呼び出しは一切消費せず、リトライされなかった不一致はステップを `failed` にします。
- **不一致はリトライに教えます。** schema の失敗は判定より前に短絡するため `judge_feedback` は空です。そこで置換子エージェントのタスクは検証器自身のメッセージ（`Your previous output failed schema validation: <フィールドパス, expected/got>.`）を `## Previous Attempt Feedback` として運び、子はステップの spawn 契約一式（`response_schema` → 構造化出力の要件、機能ロール、モデル上書き、実行タイムアウト）を継承します — schema も失敗理由も見えないリトライは推測するしかありません。
- **形は生成時にも拘束されます。** ステップが `response_schema` を宣言すると、子エージェントは**マージ済みエンベロープ**（`inject_handoff_and_result_into_schema`：業務 schema に `status`/`summary`/`details`/`errors`/`next_steps` と `handoff` サブオブジェクトを加えたもの）を LangChain の `response_format` として構築されます（生の schema は `AutoStrategy` に解決され、対応プロバイダーならネイティブ構造化出力、なければ構造化出力ツール呼び出しになります）。業務 schema のない子にも統一 `MERGED_SCHEMA`（`status`/`summary`/`handoff` 必須）が使われます。`StructuredOutputInjectMiddleware` が子の各モデル呼び出しでこのマージ済みエンベロープを維持し、宣言済み戦略の同一性を保ちます。schema プロンプトはステップの task HumanMessage の末尾に載り（system prompt には置かず）、この Tier 1 チェックが第二の網として残ります — プロバイダーのエッジケースや構造化出力ツールを呼ばないモデルはここで捕まります。ライフサイクルはマージ済みエンベロープを検証し、元の業務 schema が宣言していない `handoff` とラッパー項目を除去して（resume には純粋な業務 JSON が渡る）、正規化した handoff を `run.completion.handoff` に保存し、旧形式の業務専用 JSON も受け付けます。`sessions_spawn` は同じ `output_schema` フィールドを公開するので、ツール駆動の子も同様に拘束できます。構造化出力が拒否されると**段階的に降格**します：レベル 0（既定）はマージ済み schema を LangChain に渡し、戦略を名指す 400 でレベル 1（子が自分で `response_format={"type":"json_object"}` を送り、schema はタスクメッセージに残して結果をローカル検証）へ、さらに失敗するとレベル 2（レベル 1 + 思考オフ）へ下がります。段階は `(provider, model)` ごとに `src/data/subagent_model_caps.json` へ永続化され、再試行クロックを持ちます。24 時間 → 48 時間 → 7 日で 1 段階戻り、spawn 成功時にその下位レベルが確定します。一時的な 429 / レート制限 / タイムアウト / 接続エラーでは降格しません。システム設定 → モデル設定で一覧表示・消去できます。
- **一致**は `structured_result` + `schema_validated=true` を保存し、Tier 2 へ進みます。構造だけで内容が正しいことは決して証明されません — これが第二層の存在理由そのものです。

### Tier 2 — CompletionJudge（統一完了ゲート）

CompletionJudge は今やすべてのサブエージェントの統一完了ゲートです。古い `judge_step_result` / `step_judge.py` のステップ単位 LLM は削除されました。まず決定的な handoff 事実確認（`evidence_collector.py::verify_step_evidence`：宣言ファイルと shadow git の dirty_paths、データソース宣言と trajectory のツール呼び出し、`failed_branches` と trajectory のツール引数、`expected_evidence_chain` のカバー、`allowed_paths` の編集境界と想定外の影響（`project_root` 外への terminal 書き込みを含む））を実行します。明示的な矛盾だけがハード失敗です。失敗ブランチと想定外影響は判定器への参考情報です。硬い事実矛盾は **LLM を呼ばずに** `FAILED` とフィードバックを直接返します。それ以外では temperature 0 の補助 LLM が結果を審査し（検証済みの `structured_result` があればそれ、なければ結果テキスト）、意味判定（`done` / `continue`；プロンプトは `failed` を禁止し、モデルが返しても防御的に `done` へ強制）を返します。`CONTINUE` ルールは明示的な境界（制限/部分的な有効設定、順序またはスコープ終端の相互作用、specific-vs-blanket の優先度またはカウンター/状態分類、デフォルト/空/フォールバック入力）に対する狙った証拠も要求し、通常のタスクは追加テストが無いだけでは continue にしません。基準を持つステップでは `taskflow(action="resume")` が `run.completion.judge_verdict` / `judge_feedback` を読みます：

| 判定 | 効果 |
| :--- | :--- |
| **`done`** | ステップを `done` にし、依存先を解放します |
| **`failed`** | 共有の `_retry` シームで再ディスパッチし、判定器の `judge_feedback` を `## Previous Attempt Feedback` として代替タスクに付加します（`with_judge_feedback`）。`retry_count` が `COMPLETION_JUDGE["max_retries"]`（既定 2）に達するまで続き、予算を使い切るとステップは `blocked` になります |
| **`continue` / `drifted` / 欠落** | `COMPLETION_JUDGE["on_judge_error"]` に従います（既定 `block`；`pass` は旧版のフェイルオープン）——ブロックされたステップは判定器の理由を記録し、呼び出し側が修正・その枝の取消・再計画を行います |

挙動を変える細部：

- **決定的チェックが先に走ります。** `verify_step_evidence` は handoff 宣言ファイルと shadow git の dirty_paths、データソース宣言と trajectory のツール呼び出し、`failed_branches` と trajectory のツール引数、`expected_evidence_chain` のカバー、`allowed_paths` の編集境界と想定外の影響（`project_root` 外への terminal 書き込みを含む）を照合します。これらはモデル意見ではなく事実です。`1b_failed_branches` / `external_write` は参考情報で、`hard_failures` には入りません。CompletionJudge は証跡台帳を**消費しません** — その人間可読なトレイルは Gate C の照合専用です（[エビデンス台帳](../gates/evidence-ledger/README.ja.md)参照）。
- **モデルエラー時だけフェイルオープン。** モデルエラーやパース不能な応答は判定器内部で `done` に降格します。ステップゲートでは欠落 / `continue` / `drifted` 判定は `COMPLETION_JUDGE["on_judge_error"]`（既定 `block`）に従い、決定的な硬い矛盾だけが `failed` を生みます。
- **確定したステップだけ。** ゲート判定はステップが実際に確定したときに消費されます（`redispatched_key is None`）。リトライポリシーで再ディスパッチされたステップは基準を保持したまま、最終の resume で判定されます。
- **`taskflow(action="resume")` に `validation_criteria` を渡すと**その呼び出しの保存値を**上書き**します — 子が実際に何をしたかに基づいて締めたり正したりするためです。
- **結果テキストの予算。** `COMPLETION_JUDGE["max_result_chars"]`（8000）が判定プロンプトの見る範囲を定めます。

### そして：`done` は「設定されたゲートを通過した」という意味

ステップの `done` は、それ自体で「作業が正しい」ということにはなりません。**何の**期待も設定されていなければ（`response_schema`、`judge_criteria` / `validation_criteria`、`retry_policy`）、古い意味 —「結果が注入された」— に降格し、エラーを報告した子でも `done` になり後続を解放できます。期待を宣言する（`response_schema` は無料で、判定呼び出しの前に検証されます）か `step_outcome="failure"` を報告すれば、閉ループが捕まえます：`failed` / `skipped` / `cancelled` は実際のステップ状態になり、失敗は依存先を決して解放せず、`taskflow(action="finish")` は未解決ステップを抱えた完了を拒否します。goal loop の予算切れは代わりに `step_outcome="blocked"` を報告します。ステップは部分結果を保持し、依存側は blocked のまま残るため、エージェントが再試行・再計画・キャンセルを選べます。

## フローレベル（`taskflow(action="finish")`）

`taskflow(action="finish")` は DONE 遷移を四つの検査で順にゲートします：

| ゲート | 検査 | 拒否理由 |
| :--- | :--- | :--- |
| **A — DAG 完全性** | すべてのステップが `done` または `blocked` | `step(s) not done/blocked` |
| **B — 未解決ステップなし** | `failed`・`skipped`・`cancelled`・`blocked` のステップが無い | 該当ステップを id で示し、記録された理由を添える |
| **C — エビデンス** | フローのエビデンスに `FAIL`、`[broken]`、`[stale]` 行が無い（[エビデンス台帳](../gates/evidence-ledger/README.ja.md)参照） | `failing verification evidence` / `confirmed regression` / `stale evidence` |
| **E — 目標判定** | 有界な読み取り専用ライトフォークが、収集結果がフローの `description` を満たすかを確認 | `taskflow(action="replan")` を名指しする拒否 |

`evidence_reconciliation Phase 2` と回帰リプレイは**フェイルオープン**です：フォーク／モデルエラー、パース不能な判定、明示的な verdict がない場合も完了を妨げず通過させます。Phase 2 は呼び出し元の system prompt を固定検証付録付きで継承し（解決できない場合は専用フォールバック prompt を使用）、`{"verdict":"PASS"|"FAIL","reason":...,"failed_steps":[...]}` または旧形式の `GOAL_MET:` / `GOAL_NOT_MET:` 1 行を受け付けます。`EVIDENCE_RECONCILIATION["fork_max_turns"]`（10）がフォークの反復上限です。`evidence_reconciliation` の証跡**読み取り**は異なります：読めない collector はフロー state に `evidence_unavailable` として記録され、完了を**拒否**します — 検証できない完了を通しません。本当に**空**の台帳は通過します。`evidence_reconciliation Phase 2` は `description` を持ち、ステップ数が `EVIDENCE_RECONCILIATION["min_steps"]`（3）以上の場合にのみ走ります — 1〜2 ステップのフローは子レベルの[完了判定器](../../subagent/README.ja.md)がすでに覆っており、同じ仕事への二つ目の判定はまさにその重複だからです。`EVIDENCE_RECONCILIATION["enabled"]` はそのマスタースイッチ、`EVIDENCE_RECONCILIATION["max_result_chars"]`（4000）は渡される各結果の窓です。

## 隣接するゲート（別ページ、同じ考え方）

このページが持つのは TaskFlow のゲートです。「申告は事実ではない」という規則は他所でも繰り返され、それぞれの場所に記録されています：

- **[エビデンス台帳](../gates/evidence-ledger/README.ja.md)** — 記録された検証トレイル。その要約は `evidence_reconciliation` の入力です。CompletionJudge はそれを消費せず、決定的チェックは `verify_step_evidence` を通じて行います。
- **[サブエージェント完了ゲート](../../subagent/README.ja.md)** — 子レベルの層：CompletionJudge ゴールループ（DONE / CONTINUE、`COMPLETION_JUDGE["goal_max_turns"]` で有界。子の台帳が通過済みで陳腐化していない行を示すときは最初の呼び出しをスキップ）と完了 drain のプログラム的ゲート（`SubagentCompletionDrainMiddleware`、親側）。
- **[TodoList 強制層](../todolist/enforcement/README.ja.md)** — 計画側：E1–E7 強制層（ターン終了時の継続ゲートとその予算を含む）。
- **ループ防止** — [wiki/loop-prevention](../../loop-prevention/README.ja.md) が各ガードの高度マトリクス（ターン／ステップ／サブエージェント／パイプライン）と層ごとのフェイルオープン方針をまとめています。

## 設定

| ノブ | 既定 | 効果 |
| :--- | :--- | :--- |
| `COMPLETION_JUDGE["max_retries"]` | 2 | TaskFlow resume がステップをブロックする前に `failed` 判定を再試行する回数 |
| `COMPLETION_JUDGE["max_result_chars"]` | 8000 | 判定プロンプトの結果テキスト窓 |
| `COMPLETION_JUDGE["on_judge_error"]` | `block` | 欠落 / `continue` / `drifted` 判定を resume がどう扱うか（`pass` = 旧版のフェイルオープン） |
| `EVIDENCE_RECONCILIATION["enabled"]` | True | evidence_reconciliation Phase 2 のマスタースイッチ |
| `EVIDENCE_RECONCILIATION["min_steps"]` | 3 | evidence_reconciliation Phase 2 が走る最小フロー規模 |
| `EVIDENCE_RECONCILIATION["max_result_chars"]` | 4000 | 目標判定プロンプトの結果ごとの窓 |
| `EVIDENCE_RECONCILIATION["fork_max_turns"]` | 10 | 読み取り専用ライトフォークの反復上限 |

## テスト

`tests/agent/tools/taskflow/` がこの層を固定します：`test_validation.py`（基準の保存、判定、上書き、フェイルオープン）、`test_evidence_collector.py`（決定的 handoff / データソース / カバー / 境界チェック）、`test_completion_judge.py`（判定解析、硬矛盾 FAILED、プロンプト組み立て）、`test_resume_with_judge.py`（resume と判定：done / failed、リトライフィードバック注入、予算枯渇）、`test_finish_gate.py`（ゲート dag_completeness / unresolved_steps / evidence_reconciliation）、`test_retry_policy.py`（分類と再ディスパッチ）、`test_expectation_closure.py`（期待→実績の閉ループ規則）、`test_chain_smoke.py`（判定 → リトライフィードバック → ゴールループ → 完了ゲートをスタブ補助 LLM に対して通すスモーク）。
