# 🔁 暴走ループ防止：ガード、ブレーカー、クラッシュゲーティング

[English](README.md) · [中文](README.zh.md) · [한국어](README.ko.md) · **日本語**

> 常時稼働するエージェントが自分で立ち往生するのを防ぐ仕組み: モデル呼び出しとツール呼び出しに対するターン単位の病理ガード、バックグラウンドサービスへの指数バックオフ・ブレーカー、サブエージェント間の確実な完了通知の配送、起動時のプロセスレベル・クラッシュゲーティング、そしてすべてが失敗したときの REST / 手動エスケープハッチ。

暴走ループ(runaway loop)とは、システムが自力で抜け出せないあらゆる循環のことです。同じ文章を永遠に繰り返すモデル呼び出し、同じ失敗する引数で再試行され続けるツール呼び出し、虚空に向かって刻み続けるハートビートや cron ジョブ、親に届かない(あるいは二度届く)サブエージェントの完了通知、クラッシュして再起動した途端に同じクラッシュへ落ちるプロセス。このハーネスは無人で動くので(cron スケジュール、ハートビット起床、サブエージェント掃除、長いチャットターン)、すべてのループには、モデルに「いい子にしてね」と頼むプロンプトではなく、*システム自身が*強制する境界がなければなりません。

以下のすべてのガードには二つの設計ルールが貫かれています:

1. **劣化はするが、クラッシュはしない。** 保護機能がプロセスを落とすことはありません: バックグラウンドサービスは*停止*し、ターンは*安全に終了し*、起動ゲートはプロセスを HTTP 専用モードへ*縮小*します。
2. **必ずハッチを残す。** すべてのブレーカーには文書化された手動リセット(REST エンドポイント、状態ファイルの削除、プロセスの再起動)があります。

**一次情報:** `agent/middlewares/tool_guardrails/core.py`、`agent/middlewares/iteration_budget/core.py`、`agent/middlewares/execution_advisor/core.py`、`agent/middlewares/max_tokens_boost/core.py`、`agent/middlewares/output_repetition_guard/core.py`、`agent/wrapper/repetition_guard.py`、`agent/middlewares/heartbeat_staleness/core.py`、`agent/middlewares/heartbeat_staleness/loop_watchdog.py`、`agent/middlewares/subagent_completion_drain/core.py`、`agent/tools/subagent/announce/delivery.py`、`agent/tools/subagent/announce/idempotency.py`、`models/LLMs/provider_repetition_penalty.py`、`config/models_settings.py`、`runtime/process/periodic_backoff.py`、`runtime/process/crash_loop_breaker.py`、`skills/builtin/core/cron/scripts/base.py`、`skills/builtin/core/heartbeat/scripts/base.py`、`agent/tools/subagent/registry/sweeper.py`、`server/__main__.py`、`server/trigger/http/cron.py`、`server/trigger/__init__.py`、`server/trigger/channels/core.py`、`pub/func/message/overflow_clip.py`。

## 🎯 概要と脅威モデル

| ループの高さ | 見た目 | 防御 |
|---|---|---|
| **テキストデスループ** (モデル呼び出し 1 回) | 同じ文 / 同じ文字列が永遠にストリーミングされる | モデルファミリー別サンプリングペナルティ (`frequency_penalty` / `presence_penalty`) → `OutputRepetitionGuard` (ワーカー) + `RepetitionGuardWrapper` (メインエージェントのストリーム) |
| **ツール病理ループ** (ターン 1 回) | 同じ失敗するツール呼び出し、ピンポンペア、引数の改変 | `ToolGuardrails`: 5 種類の病理 → WARN → BLOCK → HALT、リカバリモード付き |
| **無限ターン** | モデル呼び出しが止まらない | `IterationBudget` (メイン 210 / executor 150 / その他ワーカー 120、モデル呼び出しのみ — ツール結果は無料) |
| **切断リトライスパイラル** | `max_tokens` で切断されたツール呼び出しがゴミ引数のまま実行 → エラー → モデルが再発行し、反復回数を無駄に焼く | `MaxTokensBoostMiddleware`: ミドルウェア内の有界再呼び出し(3 リトライ、ブースト上限、予算 +0) |
| **オーバーフロー再試行スパイラル** | 過大なコンテキストが拒否される → 圧縮が走る → 圧縮後のコンテキストもまだオーバーフローする → プロバイダが再びエラーを返す | `Summarization`: LLM なしのオーバーフロー・テールクリップを最初に、次に既存ルート、最後に強制リカバリ |
| **スタックしたターン** | 数分間まったく進まない (ハングしたツール、挟まったループ) | `HeartbeatStaleness` のツールハードタイムアウト → エラー ToolMessage + stale kill → `HeartbeatTimeoutError`; loop-liveness watchdog → `os._exit(75)` |
| **バックグラウンドサービスループ** | ハートビート / スイーパー / cron ティックが永遠に失敗 | `PeriodicBackoff` (枯渇 = サービス停止) / cron 降格 → 自動無効化 |
| **完了通知の消失または重複** | サブエージェントは終わったのに親が通知を受け取れない、または二度受け取る | 完了ドレイン (1 回だけ注入) + announce 再試行ラダー + 冪等キー |
| **クラッシュ再起動ループ** | プロセスが起動時にクラッシュし、スーパーバイザが同じクラッシュへ再起動 | `CrashLoopBreaker` → HTTP 専用モード |
| **それ以外のすべて** | ブレーカーがジョブを無効化したか、起動ゲートが作動した | Cron REST `failure-state` / `reset-failures`、状態ファイルのリセット |

防御は高さごとに層状になっており、一つの層をすり抜けた失敗は次の層に引っかかります:

1. **ターンレベル**: ターン単位のガードが一つの会話ターンを拘束します (テキスト、ツール、反復回数、ステイルネス)。
2. **回復の幕間**: `ToolGuardrails` の BLOCK は HALT に格上げされる前に、*管理された再試行ウィンドウ*を一度だけ得ます。
3. **バックグラウンドレベル**: 周期サービスは指数的にバックオフし、連続 5 回の失敗で*停止*します。
4. **プロセスレベル**: クラッシュ再起動ループは起動ブレーカーを作動させ、最小限の HTTP 専用モードで起動します。
5. **運用**: REST エンドポイントと文書化された手動リセット。

## ⚙️ 実装とアーキテクチャ

### ターンレベル: `ToolGuardrails`、ツール呼び出し病理検知

メインエージェント、ワーカーエージェント、バックグラウンドレビュー サブエージェントで有効です。すべてのツール呼び出し記録は評価*より前に*ターン単位状態(`state_register_mem` の `tool_guardrail_state`)へ追加されるため、しきい値は自己包含的です。「2 回の後」とは現在の呼び出しが 2 回目であることを意味し、5 回目の同一無進行呼び出し自体が np=5 に達してブロックされます。格上げラダー: ALLOW → WARN (トランスクリプトに nudge を追記) → BLOCK (説明メッセージ付きで呼び出しを拒否) → HALT (ターミナルメッセージとともにターンが安全に終了、反復予算と同じパターン)。

| 病理 | 信号 | WARN 後 | BLOCK 後 | hard-stop モード |
|---|---|---|---|---|
| 同一失敗の反復 | 同じツール + 同じ (ハッシュ化した) 引数が失敗し続ける | 2 | 5 | 5 で HALT |
| 同一ツール失敗ストーム | 同じツールが失敗し続ける、引数は変わってもよい | 3 | 8 | 8 で HALT |
| 冪等無進行 | 同一の冪等ツール（またはグループ化ツールの冪等 action）が、そのターン内で既に返した結果ハッシュを返す | 2 | 5 | 5 で HALT |
| ピンポン | 途切れない A → B → A → B の往復で、連続する 2 呼び出しがともに無進捗 | 4 | 6 | 6 で HALT |
| 引数改変 | 同じ冪等ツールが、結果の変わらない引数バリアントを巡回 | 3 変種 | 5 変種 | 5 で HALT |
| シグネチャ連続（ステータス非依存） | 同一ツール + 同一引数ハッシュの連続呼び出し。結果ステータスは問わない（terminal は 5） | 3（terminal: 5） | 警告予算を使い切った後、その正確なシグネチャ | 1 ターン最大 3 回 WARN、その後はその正確な呼び出しをターン終了までブロック。シグネチャ変更でリセット |
| 結果反復（非冪等ツール） | 引数が変わり続けても同一ツールがバイト単位で同じ結果を連続返却（`probe1.py`、`probe2.py`…） | 3 | 6 | 6 で HALT |

ネットワークコマンドの失敗はツールエラーへ橋渡しされます: `curl`/`wget`/`git fetch`/`git clone` などの非ゼロ終了は `ToolException` を投げ、`handle_tool_error` により `ToolMessage(status="error")` となって exact-failure カウンタに届きます。ローカルコマンド（pytest、コンパイラ、スクリプト）の非ゼロ終了は通常のテキスト（`status="success"`）のまま返り、agent は失敗を読んで反復できます。`web(fetch)` の HTTP 4xx/5xx も同様に raise します。シグネチャ連続はもう一つの盲点（引数が同一で成功に見える繰り返し）を捉えます。`streak_max_warnings_per_turn` 回まで警告し、予算を使い切るとその正確なツール + 引数シグネチャをターン終了までブロックします。これにより、同一コマンドを再実行し続ける退化的なループが反復予算を食い尽くせなくなります。ブロックはそのシグネチャに限定され（他の引数やツールは利用可能）、リカバリモードもバイパスします（繰り返しブロックを一度限りの再試行として解放してはいけません）。

意図的な例外が 1 つあります。テストファイル（パスに `tests/` を含む、`test_*.py`、`*_test.py`）を読む `read_file` は受け入れ検証のフィードバックであり、無駄な探索ではありません。シグネチャ連続を進めず、no-progress / ペア経路にも入らないため、アサーション失敗後に期待値を読み直せます。例外は `read_file` のみで、terminal/search やソースファイルの読み取りは通常どおり数えます。

**結果反復**はシグネチャ検出がまだ見逃すループを補います: 呼び出しごとに引数は変わるのに出力はバイト単位で同一、という形です。SWE 20261103_203547 の Sympy 実行が典型例で、agent は `probe1.py` から `probe19.py` を書き、毎回同じ `prettyForm` を出力しながら 90 回の予算を使い切り、ライブラリ本体には触れませんでした。検出器は非冪等ツールについて「ツールごとの連続同一結果」を数え（冪等ツールは既存の no-progress 連鎖が担当）、`result_repetition_warn_after` でツールごとに一度警告し、`result_repetition_block_after` でツール全体をブロックします。シグネチャブロック同様リカバリモードをバイパスし、ブロックはターン終了まで続きます。他のツール（書き込みツールを含む）は引き続き利用できるため、agent はぐるぐる回っていた変更を適用できます。

**成功したソース編集はブロックを解除します**: `patch_file` は自身の metadata で `clears_guardrail_blocks` を宣言し、ToolGuardrails はその呼び出しが成功した時点で累積したブロック・シグネチャ・結果連続記録に加え、失敗/無進捗カウンタと呼び出し記録もすべて破棄します。ガードを作動させたプローブは編集前のファイルに答えたものなので、検証ツールをブロックしたままでは新しい候補をテストできません。一方、新しい `probeN.py` を作る `write_file` はこのフラグを持たないため、自分が属するループを再び開くことはできません。

重要な詳細:

- **リカバリモード** (`recovery_mode_enabled=True` がデフォルト): 最初の BLOCK でターンが死ぬことはありません。ターンはリカバリ状態に入り、*precheck* 経路がブロックされたツールを解放するので、再試行は新鮮に評価されます。それ以降の BLOCK ごとに違反カウンタが増え、カウンタが `recovery_max_violations`(デフォルト 1)を超えると HALT に格上げされます。要するに、即席の壁ではなく管理された再試行ウィンドウです。厳格な非リカバリ挙動にするには `recovery_mode_enabled=False` を、すべての BLOCK しきい値を HALT に変えるには `hard_stop_enabled=True` を設定してください(表参照)。
- **無進捗とは停滞（stagnation、`is_stagnant`）のこと**：成功した冪等呼び出しは、**同一ツール**がそのターン内で既に同じ `result_hash` を返していた場合にのみ無進捗と判定されます。結果が変われば進捗です。グループ化ツールはツール全体のフラグではなく `idempotent_actions` を宣言できます。`action` 引数がその許可リストにある呼び出しだけがハッシュされます（TaskFlow は `create`/`plan`/`update_steps`/`resume`、`knowledge` は `read`/`list`）。許可リストはスカラーフラグより優先され、リストにない、または欠落した action は再実行可能とは扱われません。**ピンポンペア**は隣接する 2 つの呼び出しのツール名をハッシュし、*連続する 2 つ*の呼び出しが両方とも無進捗である間だけ累積します。エラーが一度でも出たり、結果が変化（非停滞）したり、成功した非冪等（変異）呼び出しが一度でもあると、累積済みのすべてのペア連続記録がゼロに戻ります。冪等ツールの結果変化も同様に引数改変として数えられなくなり、非冪等ツールの成功は引数改変状態を完全にクリアします。
- ガード状態は厳密に**ターン範囲**です: `before_agent` がリセットするので、新しいターンはクリーンに始まります。

### ターンレベル: `IterationBudget`

ターンごとに**モデル呼び出し**だけを 1 回 1 単位で数えます。ツール呼び出しのペアは合計 1 単位です——呼び出しを行う `AIMessage` を生成したモデル呼び出しで、`ToolMessage` の結果は無料です。`HumanMessage` / `SystemMessage` / 注入された system-reminder 自体は消費せず、続くモデル呼び出しだけが消費します。メインエージェントは 210、executor サブエージェントは 150、その他のワーカーエージェントは 120 (ベースデフォルト 120; メイン/サブの上限はそれぞれ 210/150 の既定値より低く設定できません)。予算が尽きたモデル呼び出しは**モデルを呼ばずに**ターミナル AIMessage を返すので、最後にツールを要求した AIMessage のツール呼び出しと結果は最後まで実行されます(ペアを壊しません)。内部の完了通知ターンは免除されます(反復回数を消費しません)。カウンタ(`iteration_budget` / `iteration_budget_used`)は通常ターンごとにリセットされます。継続ターン（goal-loop の `CONTINUE`/`DRIFTED` と steer）は `CONTINUATION_TURN` を設定し、`before_agent` は累積カウンタとブースト済み上限を保持します。元の上限の残りが 50% 以下の継続は 3 回の逓減ブースト（上限 1.5x：explore 120->180、executor 150->225）を受けますが、連続する長い結果の類似度が >80% なら拒否されます。ブーストなしで `used >= cap` なら `BUDGET_EXHAUSTED` と `goal_loop_budget_exhausted_no_boost` で確定します。旧 `run_iteration_cap` / `run_iteration_used` キーは削除されました。

### ターンレベル: `ExecutionAdvisorGate`（メインエージェント専用）

メインエージェントに搭載され、サブエージェントには決して入りません（子ビルダーは追加せず、`_active` も `:subagent:`/`:swarm:` セッションを拒否します）。1 ターン内の**読み取り/探索**ツール呼び出しを累積し、助言するだけでブロックはしません（ツールは `metadata.delegation_pressure` が `"count"` のときだけ計数され、`"exclude"` は対象外）。**5** 回（`plan_nudge_after`）で **PLANNING NUDGE** を 1 回出し、実際に登録されている計画ツールだけを挙げます——単純なタスクは `todo`、多段のタスクは `taskflow(action="plan")`。このターンで `todo` も flow 作成もしていない場合だけ発火します。`todo` だけがあり項目数が **7** 以上（`todo_count_escalate_after`）なら、`todo` が返った時点で追加の読み取りを待たずに TaskFlow への切り替えヒントを 1 回注入します。読み取り **7** 回で独自の mid-turn `abefore_model` 経路から `<system-reminder source="execution_advisor">` 警告を 1 回注入し、**12** 回でより強い escalated システムリマインダーを注入します。7/12 のメッセージは三通りです。すでに dispatch 済みの TaskFlow には「`wait_all` / `dispatch`、自分で読み続けない」と伝え、todo だけでは TaskFlow がない場合は todo をサブエージェント DAG に変換するよう明示し `sessions_spawn` には戻しません。計画がまったくない場合だけ `sessions_spawn` を提案します。TaskFlow ツールを呼ぶと保留中の todo 項目数ヒントは消え、dispatch が成功（`taskflow(action="dispatch")`、または plan の auto-dispatch）すると読み取りカウントと warn/escalate のラッチもリセットされ、メインエージェントが検査・検証した後に再作動します。失敗した spawn/dispatch はリセットしません。accepted/pending の `sessions_spawn` は状態全体をリセットします。書き込みだけでは読み取りカウントはリセットされず、ターン内のすべてのグラフ呼び出しはそのハンドオフまたは `after_agent` まで累積します。`after_agent` は計画追跡と todo 項目数のフラグを含めてすべてを消すため、新しいターンは再び計画を促されます。`SHERRY_EVAL_EXECUTION_ADVISOR=1` は明示的な評価 arm の選択子として残り、製品のメインチェーンには常に含まれます。

### ターンレベル: `MaxTokensBoostMiddleware`、ツール呼び出し切断からの復旧

メインエージェントとワーカーエージェントで有効。モデル呼び出しが切断状態
(`finish_reason == "length"` / `stop_reason == "max_tokens"`) で返り、**かつツール
呼び出しを含む**場合、ツール呼び出し JSON はゴミです：実行は必ず失敗し、モデルが
再発行し、每一輪 `IterationBudget` を無駄に焼く —— ターンガードからは一切見えない
無限リトライスパイラルです。このミドルウェアはミドルウェア層の中でそのスパイラルを
閉じます：

- 最初の呼び出しは元の `max_tokens` で実行。切断かつツール呼び出しありの場合、
  `max_tokens = base × 2^attempt`(base は `MAIN_LLM_OUTPUT_MAX_TOKEN`、デフォルト
  8192、上限 32768、最大 3 リトライ)で `awrap_model_call` 内の handler を再呼び出し。
- **構造的に有界**：handler 呼び出しは合計最大 4 回、ブースト値は上限付き、再呼び出しは
  *ミドルウェア内* で完結するため `IterationBudget` は **+0** —— 予算へスパイラルしません。
- 切断された中間結果は破棄されます。agent ループには最終(回復後)結果だけが見え、
  切断内容が checkpointer に書き込まれたり、ツール実行器に渡ったりしません。
- **ストリーミング再呼び出しは callbacks を剥離**：最初の呼び出しの切断トークンは
  すでに送信済みのため、再呼び出し前に `request.config["callbacks"]` を取り除いて
  重複出力を防ぎ、`finally` で元の値を復元します(例外時も含む)。
  ストリーミング/非ストリーミングの判定は `StreamTurn.run()` がセッション毎に設定する
  `is_stream_turn` フラグを読み——子エージェント(ainvoke)はこのフラグを持たず、
  常に非ストリーミング経路を通ります。
- テキストのみの切断(ツール呼び出しなし)はここで扱うループ問題ではありません。
  サービス層が有界な継続再ストリーム(最大 4 回)で担当します。

### ターンレベル: オーバーフロー復旧チェーン、テールクリップ → 既存ルート → 強制圧縮

コンテキスト・オーバーフローはそれ自体が一つのループです：プロバイダが過大なリクエストを拒否 → 圧縮が走る → 圧縮後のコンテキストもまだオーバーフローする → プロバイダが再びエラー。`Summarization` は三つの段でこれを囲い込み —— 最初の段は LLM を一切呼びません：

| 段階 | 機構 | LLM コスト | 実行されるタイミング |
|---|---|---|---|
| **1. オーバーフロー・テールクリップ（P1-2）** | `clip_overflow_tail`（`pub/func/message/overflow_clip.py`）が末尾の連続する `ToolMessage` バッチをスタブ化 | なし | すべての非 `fits` ルート（T1/T2/T3）の前、および各 T4/T5 回復ステップの前 |
| **2. 既存ルート** | `truncate_tool_results_only` / `compact_only` / `compact_then_truncate` | compact 系ルートで補助 LLM 1 回 | クリップ単独では推定値を線の下に戻せないときだけ |
| **3. 強制リカバリ（T4/T5）** | まずクリップ、次に圧縮 + 予算切り詰め、`MAX_OVERFLOW_RETRIES`（3）まで再試行 | compact ステップごとに 1 回 | プロバイダの payload-too-large / context-overflow エラーの後 |

クリップはメッセージを削除・並べ替え・注入しません：`ToolMessage.model_copy` で内容を置き換えるため、`id` / `tool_call_id` / `name` / `additional_kwargs` がすべて生存し、ツールペアリングと永続ウォーターマークは無傷のままです。不十分なクリップは破棄され、既存ルートが元のリストそのままで実行されます。

▶️ 詳細: [コンテキスト統治](../context-governance/README.ja.md)

### ターンレベル: テキストデスループ、サンプリング時の予防 + `OutputRepetitionGuard`

**サンプリング時の予防** (`models/LLMs/provider_repetition_penalty.py`): すべてのチャットファミリーは OpenAI 互換 / Google プロバイダーへ `frequency_penalty` / `presence_penalty` (既定 0.3 / 0.2) を送り、Ollama にはネイティブの `repeat_penalty` (1.1) を送ります。Anthropic、Bedrock、OpenAI 推論モデル (o シリーズ / gpt-5、API がこのパラメータを拒否します)、未知のゲートウェイには何も送りません。`.models` のファミリー別キー (`MAIN_LLM_FREQUENCY_PENALTY` / `_PRESENCE_PENALTY`、補助 / TaskFlow / 圧縮 / 推論モデルも同様) はグローバルな `REPETITION_PENALTY` を値ごとに上書きします: 空欄は既定値、設定値は [-2, 2] の有限数でなければなりません。モデル設定パネルは各ペアを数値入力にし、非数値キーを拒否し、範囲外の値を入力時にクランプします。これはトークンが生成される*前に*反復確率を下げ、下記のガードは事後に反応するため、二層は補完関係にあります。

**呼び出し間検知** (`OutputRepetitionGuard`、ワーカーパイプラインのミドルウェア):

- 内容は正規化され(NFKC → 空白除去 → 句読点除去)、先頭/末尾 500 文字によるデュアル `head|tail` MD5 としてハッシュ化されるため、長い出力のどちらの端でも反復を捉えます。セッションごとに 30 ハッシュのローリング履歴を保持します。
- 連続 2 回の同一出力で WARN (nudge を追記)、3 回で HALT (ターミナルメッセージ、halt フラグはターン中 sticky)。呼び出し間マッチングは内容 1 文字だけで成立するので、連続する呼び出し間で繰り返される一つの短い文だけでも有効なデスループ信号になります。
- 出力ごとの**内部検知**: 重複セグメント率 > 0.6 (句読点/改行で分割、最少 6 セグメント)、文字連続ラン ≥ 8、2〜10 文字の短い句が連続 ≥ 5 回の反復。20 文字未満の内容は誤検知を避けるためスキップします。内部警告はラベルごとにセッションごと最大 1 回発火します。
- **推論は独立して追跡**: `reasoning_content` / `reasoning` / `reasoning_text` kwargs とインラインの `<think>` / `<thinking>` / `<reasoning>` ラッパーは、別々の履歴と warned フラグに供給されます。
- このミドルウェアは正確に 6 つのセッション状態キー(`SESSION_STATE_KEYS`)を所有し、サブエージェント由来のエージェントが解体されるときに解放されます。ミドルウェア間の状態リークはありません。

**ストリーム層** (`RepetitionGuardWrapper`、メインエージェントをラップ):

- チャンクがクライアントに届く*前に*、ストリームの途中で内部反復を切り取ります: 警告を 1 つ注入した後、その呼び出しのストリームの残りを抑制します。
- HALT ショートサーキット: ターンに halt が記録されると、以降のモデル呼び出しは halt メッセージを直接返します。
- **ファントムストリームガード** (オプトイン、本番では有効): 新しい dict 入力の呼び出しが進行中のランを置き換えるとき、更新前のモデルテキストを破棄します。

### ターンレベル: `HeartbeatStaleness`、スタックしたターンのウォッチドッグ

ターンごとに 1 分タイマー(`timer_call_register`)を登録し、`heartbeat_iter` / `heartbeat_tool` カウンタを前回の観測値と比較します。進行があれば stale カウンタはリセットされます。アイドル状態のエージェントで **7** サイクル(約 7 分)、ツール実行中は **20** サイクル(約 20 分)進行がないと killed フラグが立ち、次のエージェントループ突入時に `HeartbeatTimeoutError` を投げてターンを終了します。メインとワーカーの両エージェントに登録され、ターン単位状態は `before_agent` でリセット、タイマーは `after_agent` で解除されます。

**ツールレベルのハードタイムアウト。** `awrap_tool_call` は `skip_heartbeat` でないツールに `stale_cycles_in_tool × heartbeat_interval_minutes` のタイムアウトを適用します。期限切れではログを残し、ツールタスクを放棄（キャンセルしない）し、`heartbeat_tool` / `heartbeat_skip` / `heartbeat_killed` / `heartbeat_stale` をクリアし、エラー `ToolMessage` を返してエージェントが別の方法を試せるようにします。`skip_heartbeat` ツールはこのタイムアウトをバイパスします。外部キャンセル（ユーザー stop、サブエージェントのタイムアウト/kill、シャットダウン）は引き続きツールタスクをキャンセルします。

**プロセスレベルの loop-liveness watchdog。** `agent/middlewares/heartbeat_staleness/loop_watchdog.py` は Robyn の startup handler（`server/__main__.py`）から起動されます：デーモンスレッドが 30 秒ごとに `call_soon_threadsafe` でメインイベントループをプローブし、3 回連続で応答がなければ終了コード 75 でハード終了し、fleet/デスクトップの supervisor にプロセスを再起動させます（独立した開発プロセスはそのまま終了します）。async のツールタイムアウトもハートビートタイマーも動けない loop 凍結を捕捉します。

### ターンレベル: ユーザー中断、子エージェントへの伝播、プロセスツリー

- `stop` は**セッション単位**です。対象セッションのメイン turn をキャンセルし、**ユーザー stop の経路だけ**で既存の cascade kill によりそのセッションの killable な子エージェントを停止します（`run_id` の task cancel + 永続 KILLED/reconciliation）。他のセッションのメインエージェントや子エージェントには影響しません。HITL resume / send-now の意味は変えません。
- フォアグラウンドの `terminal` / `python_repl` / PTC は独立したプロセスグループ/セッションで起動します（POSIX `start_new_session`、Windows は新しいプロセスグループ）。キャンセル/タイムアウト時は**グループ**へ SIGTERM → 有界待機 → SIGKILL（Windows `taskkill /T /F`）。`python_repl` のスレッド内子プロセスも残りません。
- 明示的な `terminal(run_in_background=True)` は stop 時に保持され、セッション削除時に記録した pgid のグループを停止します。shell 内の `&` / `nohup` はフォアグラウンド扱いでグループごと停止します。bwrap/seatbelt はプロセスグループとバックエンドの名前空間で対応し、`setsid` による脱出は P2 の境界です。
- ユーザー stop で停止した子エージェントは `[subagent:... interrupted]` として通知され（failed ではない）、steering queue に入って次 turn を待ちます。自動 turn は開始しません。メイン turn の `[interrupted]` marker は従来どおりです。

### パイプラインレベル: サブエージェント完了ドレイン + announce 再試行

**注入ドレイン** (`agent/middlewares/subagent_completion_drain/core.py`): セッションの `SteeringQueue` を再水和して排出する `before_model` ミドルウェアで、次のモデル呼び出しの直前に待機中の完了キャリアを注入します。SQLite 行はドレイン時に `CONSUMED` と印付かれるため、チェックポイント再生(HITL 再開)が同じ完了を再注入することは決してありません。消費済みの墓標行は 500 件を超えると古い順に削除されます（`PENDING` 行は触りません）。このミドルウェアは完全に fail-open です: すべての失敗はログに記録して飲み込まれ、親ターンは注入なしで続行します。これが「すでに終わった子を親が永遠に待つ」ループを塞ぎます。

**完了の合流** (`SUBAGENT_INFRA["completion_coalesce_enabled"]`、既定で有効): 同じ TaskFlow にまだ `DISPATCHED` のステップがある間、`delivery.py` は EventBus の dual-path をスキップし auto-turn も起こさず、完了を steering queue にだけ入れます。フローの最後の完了だけが通常の 3 チャネルを走ってメインエージェントを 1 回だけ起こし、その `before_model` drain が待機中のキャリアを 1 回のモデル呼び出しでまとめて注入します。スイーパーは子実行が TERMINAL になってから `TASKFLOW_INFRA["dispatched_orphan_grace_s"]`（300 秒）を超えた `DISPATCHED` ステップを `child_dead_after_grace` で失敗にするため、クラッシュ後も合流が詰まり続けません。

**配送再試行 + 冪等性** (`agent/tools/subagent/announce/delivery.py`、`idempotency.py`): ビジー状態のセッションでの完了通知は、固定ラダーで一時的失敗を再試行します(5s / 10s / 20s、最大 `announce_retry_max=3`; コンパクションエラーは 1s / 2s / 4s / 8s)。永続的失敗は再試行されません。すべての配送は `subagent_announce:{run_id}:gen:{generation}` をキーとして有界なインメモリ冪等セットに記録されるため、再試行された announce が二重注入することはできません。再試行の枯渇 → run は FAILED; ソフト再試行上限 → SUSPENDED; `max_announce_retry_count`(10)回の再試行に達した run、または 24 時間の年齢上限を超えた run は破棄されます。スイーパーの孤児回収と合わせて、サブエージェントライフサイクルの配送側に境界が引かれます。

### バックグラウンドレベル: `PeriodicBackoff`、ブレーカー一つ、サービス三つ

`runtime/process/periodic_backoff.py` は純粋な状態機械です(スレッドなし、I/O なし):

- `record_failure()`: `consecutive_failures += 1`; `current_interval = min(base × factor^n, max_interval)`; `consecutive_failures >= max_consecutive_failures` で枯渇。
- `record_success()`: 完全リセット。デフォルト: `factor=2.0`、`max_interval=7200s`、`max_consecutive_failures=5`。

| サービス | 基本間隔 | 失敗間隔 | 枯渇時 |
|---|---|---|---|
| ハートビート (`skills/builtin/core/heartbeat/scripts/base.py`) | 1800s (`HeartbeatConfig.interval_s` と一致) | 3600s → 7200s → 7200s → 7200s | CRITICAL ログ ("paused ... manual recovery required"); ループは return するので、サービスは止まるがプロセスは生き続ける |
| サブエージェントスイーパー (`agent/tools/subagent/registry/sweeper.py`) | 60s (`sweeper_interval_seconds`) | 120s → 240s → 480s → 960s | CRITICAL ログ; `_running=False` がスイープタスクを終了させる |
| cron ジョブブレーカー (下記) | ジョブごと、基本 5s | 降格 → 無効化 | ジョブ自動無効化 |

知っておくべき意味論:

- ハートビートは tick の*内部で*成功を記録し(tick は自身のエラーを飲み込む)、本当の tick 失敗だけがカウントされます。一時停止後も `trigger_now()` は機能します: 手動のつつきは眠っているループを迂回します。
- `stop_sweeper()` はバックオフオブジェクトを破棄し(`_backoff=None`)、手動で再開したスイープは新鮮な状態で始まります。バックオフオブジェクトは遅延生成(`_get_backoff`)で、import 時には作られません。
- 本番ではスイーパーは `server/trigger/channels/core.py` の `_schedule_sweeper` が起動し、コルーチンをメインイベントループへ乗せます(`run_coroutine_threadsafe`); この配線は `tests/agent/tools/subagent/registry/test_sweeper_wiring.py` がカバーします。
- バックオフ状態は Python オブジェクトの中にあります: プロセスを再起動すればハートビートとスイーパーのブレーカーはリセットされます。

### バックグラウンドレベル: cron ジョブ失敗ブレーカー

`skills/builtin/core/cron/scripts/base.py` のジョブごとの状態機械(`CronJobFailureState`、メモリ専用。`enabled` フラグを除き `cron_jobs.json` には書き込まれない):

| 連続失敗 | 効果 |
|---|---|
| 1-4 | ジョブは普段どおり失敗: ステータスを error にマーク、WS ベル通知 |
| ≥ 5 (降格) | バックオフウィンドウ内はトリガーをスキップ: 最後の失敗から `min(5000ms × 2^(n-5), 300000ms)` |
| ≥ 10 | `enabled=False` を永続化; 最善努力の通知をジョブの payload チャンネルへ |

- **記録してから再スロー:** 失敗をまず記録し、それから例外をそのまま再スローするので、ステータス/エラー報告は無傷のまま保たれます。
- **一回きりの `at` ジョブは免除** (二度発火し得ないため、単一の失敗はループではない)。
- 成功は状態を完全にリセットします。手動の `enable_job` はこれを消し、REST `reset-failures` エンドポイントは*ブレーカー自身が*無効化した場合にだけ再有効化するので、オペレータによる無効化は保持されます。

### プロセスレベル: `CrashLoopBreaker` + 起動ゲーティング

`runtime/process/crash_loop_breaker.py` はブートジャーナルを `src/data/boot_lifecycle.json` に永続化します(キー: `{ts, clean, reason}` エントリを持つ `boots`、reason は 200 文字上限; `last_exit_clean` は一回限りのマーカー):

| パラメータ | 値 | 意味 |
|---|---|---|
| `TRIP_THRESHOLD` | 3 | 作動に必要な不潔なブート回数 |
| `WINDOW_S` | 300 | 5 分ウィンドウの中で |
| `RETENTION_S` | 3600 | ブート記録は 1 時間後に刈り込み |

起動シーケンス (`server/__main__.py`)、順に:

1. `was_last_exit_clean()` が `record_boot(clean=..., reason="startup")` がマーカーを消費する**前に**、一回限りのマーカーを読みます。
2. `atexit.register(mark_clean_exit)`: *グレースフル*なシャットダウンは次のブートをクリーンと印付けます。これが自己修復です。一度きれいに終了すれば、古い不潔な記録は 5 分ウィンドウから自然に消えていきます。
3. 作動したら (5 分以内に 3 回以上の不潔なブート): `SHERRY_HTTP_ONLY=1` を設定、CRITICAL ログ、**HTTP 専用モード**で起動:
   - `init_agent_core()` は依然として走るので、チャットは動き続けます。
   - キュレータと cron のバックグラウンド初期化はスキップされ、`server/trigger/__init__` はチャンネルマネージャとサブエージェントの import をスキップするので、ハートビートサービスとスイーパーも決して始まりません。
   - HTTP/WS ルートと cron REST API は生きたままです。

手動リセット: `src/data/boot_lifecycle.json` を削除するか、単に一度きれいに終了してウィンドウの自然減衰に任せるだけです。

### 層のマトリクス: どの層が何を捕まえるか

| 層 | メカニズム | 捕まえるもの |
|---|---|---|
| ミドルウェア (グラフ内、ターンごと) | `ToolGuardrails`、`IterationBudget`、`MaxTokensBoostMiddleware`、`OutputRepetitionGuard` / `RepetitionGuardWrapper`、`HeartbeatStaleness`、`SubagentCompletionDrain` | ツール病理、無限ターン、切断されたツール呼び出しスパイラル、テキストデスループ、スタックしたターン、欠落した完了注入 |
| プロセス (バックグラウンドサービス) | `PeriodicBackoff` (ハートビート、スイーパー)、cron 失敗ブレーカー、announce 再試行ラダー + 冪等性 | サービス再試行ストーム、失敗するスケジュールジョブ、重複する完了配送 |
| 起動 (プロセスライフサイクル) | `CrashLoopBreaker`、`server/__main__` ゲーティング、`trigger.__init__` の早期終了 | クラッシュ再起動ループ |
| インフラ / 運用 | cron REST ハッチ、HTTP 専用 env、状態ファイル削除 | オペレータの介入が要る、動けなくなったブレーカー状態 |

## 🚦 完了ゲート：有界リトライと検証済み完了

ループは*早すぎる完了*や*上限のないリトライ*からも生まれます。四つの品質ゲートがその隙間を埋め、TaskFlow とサブエージェントのライフサイクルに載ります。判定器のモデル障害は内部で `done` へフェイルオープンしますが、TaskFlow ステップゲートでの欠落 / `continue` / `drifted` 判定は `COMPLETION_JUDGE["on_judge_error"]`（既定 `block`）に従うため、本当の否定結果は進行を妨げます。

### ステップレベル: CompletionJudge + 有界リトライ

独立したステップ単位 LLM 判定器（`agent/tools/taskflow/step_judge.py`）は削除されました。CompletionJudge が今やすべてのサブエージェントの統一完了ゲートです：まず決定的な handoff 事実確認（`evidence_collector.py::verify_step_evidence`：宣言ファイルと shadow git の dirty_paths、データソース宣言と trajectory のツール呼び出し、`failed_branches` と trajectory のツール引数、`expected_evidence_chain` のカバー、`allowed_paths` の境界（`project_root` 外への terminal 書き込みの参考情報を含む））を実行し、その後 temperature 0 の補助 LLM が意味判定（`done` / `continue`；プロンプトは `failed` を禁止し、モデルが返しても防御的に `done` へ強制）を返します。硬い事実矛盾は **LLM を呼ばずに** `FAILED` とフィードバックを直接返します。基準を持つステップ（`taskflow(action="run_task")` または `taskflow(action="resume")` が設定）に対してのみ起動し、`run.completion.judge_verdict` / `judge_feedback` を読みます。

- `failed` は共有の `_retry` シームでステップを再ディスパッチし、`with_judge_feedback`（`## Previous Attempt Feedback`）で判定器のフィードバックを注入します。ステップの `retry_count` が `COMPLETION_JUDGE["max_retries"]`（既定 2）未満の間だけ続きます。
- 欠落 / `continue` / `drifted` 判定は `COMPLETION_JUDGE["on_judge_error"]`（既定 `block`；`pass` は旧版のフェイルオープン）に従い、判定器の理由とともにステップをブロックします。
- モデルエラーやパース不能な応答は判定器内部で `done` へフェイルオープンします。CompletionJudge は証跡台帳を消費しません（Gate C が照合します）。

`COMPLETION_JUDGE`：`enabled=True`、`goal_max_turns=5`、`fact_check=True`、`max_retries=2`、`max_result_chars=8000`、`on_judge_error="block"`。

### サブエージェントレベル: 完了判定器 + goal loop 予算

`agent/tools/subagent/spawn/completion_judge.py` は `complete_subagent_run` が確定する前に子実行の最新応答を審査し、`done` / `continue` を返します。`continue` 判定は判定器の `continuation_prompt` を子の次の人間ターンとして注入し、実行は同じ checkpoint スレッド上で継続します。

- `goal_max_turns`（最初のターンを含む）は安全網です。継続ターンは逓減ブーストで per-turn 予算を拡張し、DONE 判定なしで枯渇すると `BUDGET_EXHAUSTED` と `error="goal_loop_budget_exhausted"`（ブーストなしなら `goal_loop_budget_exhausted_no_boost`）で確定します。
- すべての spawn で実行されます：完了判定器は常に作動し、`sessions_spawn` が公開するのは予算上書きの `goal_max_turns`（既定 5）だけです。単一ターン予算（`goal_max_turns=1`）なら子は一度だけ実行されます。
- Fail-open：モデルエラーや応答が解析不能な場合は `done` に縮退するため、判定器がサブエージェントをループに閉じ込めることはありません。

### パイプラインレベル: 証跡台帳と完了ゲート

台帳そのもの——共有 SQLite 検証トレイル（`src/data/registry.db` (`evidence_events` table)、WAL、行は不変で遅延保持期間あり）で、古さは読み取り時に導出されます——には専用ページがあります：[エビデンス台帳](../long-running-tasks/gates/evidence-ledger/README.ja.md)。ここでループを閉じるのは、それを読むゲートです：

`taskflow_finish.py` は DONE 遷移を三つの検査で順にゲートします：

| ゲート | 検査 | 拒否理由 |
|---|---|---|
| **A — DAG 完全性** | すべてのステップが `done` または `blocked` | `step(s) not done/blocked` |
| **B — ブロックなし** | どのステップも `blocked` でない | `step(s) are blocked` |
| **C — フロー証跡** | フローの証跡に `FAIL` も `[stale]` 行もない | `failing verification evidence` / `stale evidence` |

フォーク、回帰リプレイ、目標判定は fail-open です：フォーク／モデルエラーや明示的な PASS/FAIL がない判定は完了を妨げず通過させます。Phase 1 の証跡**読み取り**は例外で、読めない collector は `evidence_unavailable` として記録され完了を拒否します。オプトインの第 4 チェック **evidence_reconciliation Phase 2** は、有界な読み取り専用ライトフォーク（呼び出し元の system prompt を検証付録付きで継承、`EVIDENCE_RECONCILIATION["fork_max_turns"]` = 10）で収集結果がフローの `description` を満たすかを確認します；`{"verdict":"PASS"|"FAIL","reason":...,"failed_steps":[...]}` または旧形式の `GOAL_MET:` / `GOAL_NOT_MET:` 1 行を受け付け、フローのステップ数が `EVIDENCE_RECONCILIATION["min_steps"]`（3）以上のときだけ実行され、それ未満のフローは子レベルの判定に委ねられます。

### パイプラインレベル: 完了 drain のプログラム的ゲート

`SubagentCompletionDrainMiddleware` は drain された各完了バッチをセッションの検証証跡と照合します：キャリアはそのまま注入され、セッションに合格した証跡がない場合はその後ろに必須検証メッセージが追記されます。ゲートは fail-open で、証跡照会が利用できなくてもターンを止めません。注入される行は `metadata.origin`（ここでは `quality_gate`、他は `subagent_completion` / `task_intent` / `todo_continuation`）を持ち、その出所が永続化されるため、チャットはそれを「ユーザーが書いたメッセージ」ではなく中立なカードとして表示します。

### 計画レベル：SYSTEM verify todo

空でない計画はすべて末尾に 1 つの SYSTEM `[VERIFY]` todo を持つ——work todo の
最小件数はなく、1 件だけの計画も検証される（`metadata.kind="verify"`、常に最後、
priority high）。todolist service が各変更（`replace`/`add`/`patch`/`remove`）後に
維持する：末尾を保ち、work todo が 1 件も残らないときだけ削除し、
`:subagent:`/`:swarm:` セッションには挿入しない。モデルは偽造できない——ツール schema に `metadata` はなく、store は
システム専用引数でのみその列を書き、`replace` にコピーされたテンプレート行は
正確に剥がす。証拠はモデルが書ける `notes` フィールドに入る。

verify todo の受け入れ検証は呼び出し側が**自分で**行う。この todo に対して reviewer サブエージェントは spawn も待機もされない。完了ゲートは、全 work todo が終局であること、Phase 1 の事実照合で実行エージェントの handoff と evidence ledger が照合済みであること（確認済みの矛盾は完了をブロック）、Intent Anchor（目標 / 必須 / 禁止）が逸脱していないことを要求する。直接 cancel は計画全体がキャンセルされた場合にのみ許される。verify のみのターンでは `PlanContinuationEnforcer` が自検証ディレクティブを注入し、呼び出し側に各受け入れチェックの実行、`intent_match` + `intent_deviations` の報告、および失敗・逸脱した todo の証拠付き再オープンを求める——再 spawn 予算も「reviewer なし」の脱出指令もない。実行中の TaskFlow ステップ子エージェントは `TODOLIST_INFRA["verify_settle_wait_s"]` で落ち着くのを待つ（完了はブロックせず、まだ落ち着いていなければ警告を注入）。受け入れ失敗は呼び出し側が該当 todo を再オープンして戻す。通過済みは completed のまま。cancelled verify は skill 抽出を阻止する（`_detect_todo_all_complete`）。

このゲートで `dirty_paths(...)` が変更済みパスを報告すると、`_assert_transition_allowed`
は Gate C の読み取り専用ツール面を使い、有界な `fork_agent(mode="light")` を
`TODOLIST_INFRA["verify_fork_max_turns"] = 30` 輪で追加実行します。例外や明確でない
verdict は fail-open です。明示的な `VERIFY_FAIL` は `failed_todos` に挙げられた todo
だけを再オープンし、verify は pending のままです。変更がなければ呼び出し側の
プロンプト級セルフチェックは変わりません。

## 📊 優先順位マトリクス

| ガード | 高さ | 状態の住処 | リセットのタイミング |
|---|---|---|---|
| `ToolGuardrails` | ターン (ツール呼び出し) | `state_register_mem` (`tool_guardrail_state`) | 毎ターン (`before_agent`) |
| `IterationBudget` | ターン (モデル呼び出し回数) | `state_register_mem` | 通常ターン（継続は累積を保持） |
| `MaxTokensBoostMiddleware` | モデル呼び出し (切断) | `request.model_settings` + `is_stream_turn` フラグ | 毎ターン; フラグは `_cleanup` でクリア |
| `OutputRepetitionGuard` | ターン + セッション (テキスト) | 6 つのセッションキー | halt フラグはターンごと、ハッシュ履歴はセッションごと (サブエージェント解体で解放) |
| `RepetitionGuardWrapper` | ストリーム呼び出し (テキスト) | in-flight + halt キー | モデル呼び出しごと |
| `HeartbeatStaleness` | ターン (実時間) | `heartbeat_*` キー + 1 分タイマー | 毎ターン |
| `SubagentCompletionDrain` | ターン (注入) | SteeringQueue 行 (SQLite) | ドレイン時に行を CONSUMED とマーク |
| Announce 再試行 + 冪等性 | ラン (配送) | インメモリ冪等セット + run 記録 | 成功 / 再試行上限 / 24 時間失効 |
| `PeriodicBackoff` (ハートビート / スイーパー) | サービス (ティック) | Python オブジェクト | 成功 / プロセス再起動 / `stop_sweeper` |
| cron 失敗ブレーカー | ジョブ (トリガー) | インメモリ `CronJobFailureState` | 成功 / `reset-failures` / 手動 `enable_job` |
| `CrashLoopBreaker` | プロセス (ブート) | `src/data/boot_lifecycle.json` | クリーン終了による減衰 / ファイル削除 |

一つのターンの中で、ターンガードは互いに直交し並行して発動します: `OutputRepetitionGuard` / `RepetitionGuardWrapper` は*テキスト*を、`ToolGuardrails` は*ツール呼び出し*を、`IterationBudget` は*回数*を、`HeartbeatStaleness` は*実時間*を守ります。最初に作動したものがターンを終わらせ、互いを妨げません。そのすべてが見逃したら、バックグラウンドブレーカーが*次の*トリガーを拘束し、起動ブレーカーが*次の*プロセスを拘束します。

## 🛠️ 設定と使い方

- **すべてのしきい値はコードのデフォルト値です** (dataclass / コンストラクタパラメータ)。意図的に環境変数は用意していません。注目点として、`config/schema.py` の `max_tool_iterations = 40` はミドルウェアには*消費されず*（予算は明示的に渡されます: メイン 210 / executor 150 / その他のワーカー 120）、`HeartbeatConfig.interval_s = 1800` はハートビートサービスのデフォルトと一致しますが、サービスはデフォルト値で構築されます。
- `TOOL_CALL_TIMEOUT_MINUTES` (`sherry.jsonc` でデフォルト 5) は現在**ドキュメント専用**です: これを消費するコードはありません。実際に有効なツール別の上限は定数です(web 検索 15s、ターミナルと python REPL は同じ 120s の既定値を共有)。これをループ境界として当てにしないでください。
- ワーカーはミドルウェアとして `OutputRepetitionGuard` を受け取り、メインエージェントは `RepetitionGuardWrapper` でラップされます(ミドルウェアフックは生のストリームチャンクを見えません)。
- `MaxTokensBoostMiddleware` は環境変数ノブを持つ唯一のガードです: `MAIN_LLM_OUTPUT_MAX_TOKEN`(デフォルト 8192)がインポート時に読まれブーストの base になります; 上限(32768)とリトライ回数(3)はコード定数です。
- `ToolGuardrails` のノブ: `warnings_enabled` (デフォルト True)、`hard_stop_enabled` (デフォルト False、BLOCK はブロックのまま)、`recovery_mode_enabled` (デフォルト True)、`recovery_max_violations` (デフォルト 1)、`streak_warn_after` (3)、`streak_max_warnings_per_turn` (3)。ツールは自身の metadata で署名しきい値を上書きできます(terminal は 5 を宣言)。警告予算を使い切ると、その正確な繰り返しツール + 引数シグネチャはターン終了まで BLOCK されます(異なる引数バリアントは引き続き許可)。`result_repetition_warn_after`(3) と `result_repetition_block_after`(6) が結果反復を制御します。
- Announce 配送のノブ (サブエージェント announce 設定): 5s / 10s / 20s の一時的遅延を伴う `announce_retry_max=3`、さらに `max_announce_retry_count=10` と 24 時間の run 失効。

手動回復のチートシート:

| 状況 | 対処 |
|---|---|
| cron ジョブがブレーカーで自動無効化された | `POST /cron/reset-failures {"id": ...}` (ブレーカーが無効化したジョブだけを再有効化) |
| cron ジョブのブレーカー状態を調べる | `POST /cron/failure-state {"id": ...}` (未知のジョブ → 404、失敗したことのないジョブ → ゼロの状態) |
| ハートビートが一時停止中 (tick 5 回失敗) | プロセスを再起動; `trigger_now` は依然として一回きりの tick を発火できる |
| スイーパーが停止中 (バックオフ枯渇) | プロセスを再起動; 新しいスイープは新しいバックオフで始まる |
| 起動ゲートが作動済み (HTTP 専用) | 一度きれいに終了するか、`src/data/boot_lifecycle.json` を削除する |

## 🧪 テスト

| スイート | カバー範囲 |
|---|---|
| `tests/agent/middlewares/test_tool_guardrails.py` | 病理検知、格上げラダー、リカバリモード |
| `tests/runtime/test_periodic_backoff.py` | 間隔の計算、枯渇、成功リセット |
| `tests/runtime/test_crash_loop_breaker.py` | 作動ウィンドウ / 保持、クリーンマーカー、壊れた状態 |
| `tests/skills/builtin/core/cron/test_cron_failure_breaker.py` | 降格 → 無効化、リセットの意味論 |
| `tests/skills/builtin/core/heartbeat/test_heartbeat_backoff.py` | サービスバックオフ配線、枯渇時の一時停止 |
| `tests/agent/tools/subagent/test_sweeper_backoff.py` | スイーパーバックオフ配線、ループ停止 |
| `tests/agent/tools/subagent/registry/test_sweeper_wiring.py` | スイーパー起動配線 |
| `tests/server/test_crash_gating.py` | 起動ゲーティング、HTTP 専用モード |
| `tests/server/test_cron_api.py` | Cron REST、failure-state / reset-failures を含む |
| `tests/agent/middlewares/test_token_limit_continuation.py` | 切断検出、テキスト継続ループ、ブースト再呼び出し(callbacks 剥離を含む) |
| `tests/agent/tools/subagent/test_max_tokens_boost_wiring.py` | 子エージェントのミドルウェア配線、非ストリーミングデフォルト |

## ⚠️ 正直さと限界

- **ターンガードは設計上、ターン範囲です**: 新しいターンは新しいガード状態で始まります。ターンをまたぐ反復の検知は `OutputRepetitionGuard` の領域(セッション範囲の履歴)であって、ツールガードレイルの領域ではありません。
- **インメモリのブレーカー状態は再起動を生き延びません**: ガードレイル/反復/反復予算の状態はもともとターンまたはセッション範囲であり、cron 失敗カウンタはプロセス再起動で失われます(永続化された `enabled` フラグは失われません)。ハートビート/スイーパーのバックオフは Python オブジェクトに住んでいます。したがって再起動は常にリセットであり、ときには気前のよすぎるリセットです。
- **枯渇したサービスは再起動まで止まったままです**: 一時停止したハートビートや停止したスイーパーには、実行時に再武装する API がありません("manual recovery required" は文字どおりの意味です)。プロセス自体は提供を続けます。
- **クラッシュゲートはウィンドウベースです**: 5 分より離れて間隔が空いたクラッシュループは決して作動せず、状態ファイルを削除するスーパーバイザはそれをリセットします。このファイルはブレーカーの記憶であり、手動のエスケープハッチでもあります。
- **`hard_stop_enabled` はデフォルトで False です**: 厳格モードでは、同一ツールの失敗と hard-stop 変換された BLOCK だけが HALT に達し、他の病理は BLOCK で止まります(リカバリモードの影響を受けます)。
- **内容の正規化は両刃の剣です**: 空白/句読点の除去はハッシュをフォーマットノイズに強くしますが、毎回*言い換えながら*ループするモデルはハッシュベースの検知を回避します。内部のセグメント/連続ラン検知器が部分的にカバーします。完全に言い換えられたループは範囲外です。
- **リカバリモードはモデルに失敗の余地を与えます**: しつこい病理は HALT の前に、管理された再試行を一度支払います。即席の壁を望むオペレータは `recovery_mode_enabled=False` を設定すべきです。
- **`TOOL_CALL_TIMEOUT_MINUTES` は宣言されているのに読まれていません**: `sherry.jsonc` に存在し(ルート README にも記載されています)、今日これを消費するコードはありません。上に列挙したツール別定数が本当の境界です。
- **HTTP 専用モードは縮小されたフットプリントであって、ロックダウンではありません**: チャット、HTTP/WS ルート、cron REST は設計上、生きたままです。目的は*クラッシュループ*を断ち切ることであり、プロセスを空気遮断することではありません。
