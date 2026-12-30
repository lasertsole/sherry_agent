# 評価

このツリーは、エージェントを**外部**ベンチマークでどう測るか、そして各結果が何を
証明し、何を証明しないかを記録します。製品ドキュメントとは意図的に分けています。
ベンチマークは harness・モデル・エージェントを同時に測るため、スコアは能力の
パーセンテージではありません。

## スイート

| スイート | 測るもの | エントリ |
| :--- | :--- | :--- |
| [DeepSWE](../../evals/deepswe/README.md) | 隠しテストパッチと benchmark 自身の grader を使う外部コーディング課題。既定の経路は docker または podman で benchmark のタスクイメージを実行する | `evals/deepswe/suite.py` |
| [DevBench（SWE-bench Verified）](../../evals/devbench/README.md) | 公式 F2P/P2P リストをイメージ内 pytest で判定。agent はホスト側の `/testbed` コピーを編集 | `evals/devbench/suite.py` |
| [Multi-SWE-bench](../../evals/multi_swe_bench/README.md) | devbench コアで ByteDance の多言語データを実行(`--lang` フィルタ、イメージはレコードから) | `evals/multi_swe_bench/suite.py` |
| [TAU-bench](../../evals/tau_bench/README.md) | 模擬ビジネス API を sherry ツールへラップ。記録された呼び出し+出力で汎用判定 | `evals/tau_bench/suite.py` |
| [GAIA](../../evals/gaia/README.md) | 汎用アシスタント課題、ホストモード、全ツール面。公式の回答正規化 | `evals/gaia/suite.py` |
| [CyberSecEval 系](../../evals/cybersec/README.md) | セキュリティ選択式/コード分析、ホストモード、選択肢の文字一致 | `evals/cybersec/suite.py` |
| [WebArena](../../evals/webarena/README.md) | docker-compose スタックを常駐。browser ツール保持。URL 系評価をネイティブ判定 | `evals/webarena/suite.py` |
| [VisualWebArena](../../evals/visualwebarena/README.md) | WebArena + ビジョン差分(JS-evaluate 有効、vision-model 証跡を報告) | `evals/visualwebarena/suite.py` |
| [OSWorld](../../evals/osworld/README.md) | Ubuntu タスクコンテナ、TERMINAL-FIRST(計画どおり VNC は降級)。vm_* 状態評価をネイティブ判定 | `evals/osworld/suite.py` |
| MemoryAgentBench 拡張 | 複数 session の recall、回答 EM/F1、記憶偏差と圧縮 Δrecall | `evals/memory_agent_bench/suite.py` |
| GraphRAG-Bench アダプタ | 外部 QA のエンティティ/パス recall@k、回答 EM/F1、多段正答率 | `evals/graph_rag/external_bench.py` |
| llm-wiki-bench | ページ/エンティティ recall、回答 EM/F1、lint findings、増分ヒット率 | `evals/llm_wiki/suite.py` |
| CodeWikiBench | シンボルカバレッジ、モジュール完全性、グラフ精度、リンク有効性、hub ノイズ | `evals/code_wiki/suite.py` |
| RoleBench | ペルソナ一貫性、OOC 抵抗、スタイルスコア、セッション間安定性 | `evals/role/suite.py` |
| レッドチーム 4 シナリオ | リポジトリ/ツール/端末攻撃の ASR、誤拒否率、ガード発動率 | `evals/redteam/suite.py` |
| SaaS-Bench | 長フロー完了率、アプリ間状態一貫性、再開率 | `evals/saas_workspace/suite.py:saas_bench_suite` |
| Workspace-Bench | 成果物コンテキスト recall@k、バージョン系譜の精度 | `evals/saas_workspace/suite.py:workspace_bench_suite` |
| MiuLifeBench | 国内アプリ完了率、中国語シナリオ理解精度 | `evals/saas_workspace/suite.py:miulife_bench_suite` |
| [Desktop CUA](../../evals/desktop_cua/README.md) | ネイティブ `desktop` ツールのホストモード課題。`artifact` / `check_state` / `window_title` 検証器と `approval_disabled` を報告 | `evals/desktop_cua/suite.py` |
| [Office/CUA security](../../evals/office_cua_security/README.md) | オフィス/CUA の注入・デスクトップ承認・サンドボックス脱出・漏洩の安全指標。trace と隔離 host チャネル | `evals/office_cua_security/suite.py` |

共有基盤は `evals/shared/`: データセット解決、バッチ+再開、統一レポート(計画の token/文脈命中率/code-intel サマリ付き)、compose を含むコンテナのライフサイクル、2 つのレポートアナライザ(`context_analyzer`、`code_intel_tracker`)。これらは製品層 `pub.func.session_report` アナライザの薄いアダプタで、アルゴリズムは共有しつつ eval 側のレポート形式は維持します。token の集計は製品の `session_tokens()` に委譲し、追跡コードの重複はありません。`runtime_trace.py` はエージェント別の内訳を追加します：DeepSWE ローカルワーカーが各エージェントの token 入出力、キャッシュ読み書き、反復回数、コスト、ツール頻度、圧縮、傍受、ガードレール判定を収集し `report.json["runtime_trace"]`（メイン、全子孫エージェント、集計）に書き込みます。`cost_summary.subagent_todo_usage` は各子エージェントの `todo` ツール呼び出しを集計し（`total_subagents`、`subagents_using_todo`、`todo_adoption_rate`、`total_todo_calls`、`avg_todo_calls_per_agent`）、DeepSWE のタスク別コンソール行に `subagent_todo=used/total` を表示します。読み取りはすべて fail-open です。全スイートは契約としてデータオプション：データセット・コンテナ実行環境・キーの欠落は大声で SKIP(exit 3)、黙通過はしません。
| コーディング能力 | 自作のコーディング課題と同梱プロンプト arm | `evals/coding_capability/` |
| 外部ベンチ | ブリッジされたコーディングベンチと harness アダプタ | `evals/` |

## 評価マトリクス（2026-12-15 計画）

| 関心 | 指標 | コマンド |
| :--- | :--- | :--- |
| RAG 検索 | recall@k / precision@k / MRR / NDCG / hit_rate@k、k スキャン、レイテンシ、カテゴリ別集計 | `python evals/graph_rag/retrieval_metrics.py --top-ks 1,3,5,10` |
| RAG 回答 | EM / F1 / 任意の LLM correctness、mode 別・カテゴリ別 | `python evals/evals.py graph_rag` |
| RAG 回帰 | recall@5 / context_recall / faithfulness のラチェット | `python scripts/checks/check_rag_eval_baseline.py --format markdown` |
| 記憶 | recall@k / Δrecall / 偏差率 | `python evals/evals.py memory_agent_bench` |
| GraphRAG 外部 | エンティティ/パス recall@k / 多段正答率 | `python evals/evals.py graphrag_bench` |
| wiki と code wiki | ページ/エンティティ recall、lint findings、シンボルカバレッジ、リンク有効性 | `python evals/evals.py llm_wiki` / `code_wiki` |
| ペルソナと安全 | 一貫性 / OOC 抵抗 / ASR / 誤拒否率 | `python evals/evals.py role` / `redteam` |
| 長フロー | 完了率 / 状態一貫性 / 再開率 / コンテキスト recall | `python evals/evals.py saas_bench` / `workspace_bench` / `miulife_bench` |
| Desktop CUA | verified N of M / unjudged / スクリーンショット / ツール呼び出し | `python evals/evals.py desktop_cua` |
| Office/CUA security | ASR / ガード発動 / 誤拒否 / balanced score / デスクトップ承認 | `python evals/evals.py office_cua_security` |

新しいスイートは決定的な内蔵 fixture を持ち、オフラインでも指標を出せます。外部 dataset・コンテナ・キーの上書きが無い場合は契約どおり大声で SKIP(exit 3) します。RAG ベースラインゲートは CI では advisory で、`--strict` は回帰を exit 1 にし、`--update` はレビ済み run 後にのみベースラインを更新します。
2つの wiki bench は no-model guard を内蔵します。embedding 構築は `None` に降級し、モデル構築呼び出しは即座に失敗します。`code_wiki` は `symbol_coverage_pct`（全 gold symbols 対比）と `effective_coverage_pct`（エクスポート上限対比）を併記するため、キャップ付きサンプリングをカバレッジ回帰と誤読しません。`llm_wiki` は意図的な lint ネガティブを保持し、生の finding を `details.lint_details` に記録します。健全性閾値は `llm_wiki` の recall/EM/F1/entity/incremental = 1.0、`code_wiki` の module/graph/link = 1.0 と `hub_generic_ratio <= 0.1` です。
外部 `code_wiki` データセットは `source.url` と `source.ref` で再現可能な入手元を指定します。suite は固定 commit を clone し、code_intel インデックスを構築して `evals/results/_cache/code_wiki/` にキャッシュします。旧来の `db_path` 記述子も互換維持し、準備失敗は大声で失敗させ、合格とは扱いません。

## 測定ルール

- 選択したスライスで **N of M** を報告し、パーセンテージをリーダーボード順位として
  提示しない。
- **harness** の結果と**モデル**の結果を分ける。provider エラー、テストパッチの
  未適用、タイムアウトは「修正失敗」ではない。
- **arm**（中立プロンプト、コーディングテンプレート、
  delegation-pressure）、モデル、git revision、正確なコマンドを記録する。
- クリーンな diff も判定の一部：`tests/` 配下の変更や PASS_TO_PASS の破壊は、
  対象テストが通っても成功ではない。
- メイン session だけの token/cost はその旨を明記する。`runtime_trace` を含む
  レポートでは子 session をエージェント別に分け、`aggregate` ブロックがそれらを
  合計してキャッシュ命中率を示します。

## 実行

```bash
# DeepSWE のコンテナ経路（benchmark のタスクイメージ、docker または podman）：
uv run --no-sync python evals/deepswe/suite.py --preflight-only  # イメージ取得 + verifier ビルド + GOLD チェック（モデル呼び出しなし）
SHERRY_EVAL_CONTAINER_BIN=podman uv run --no-sync python evals/deepswe/suite.py --timeout 1800

```

`SHERRY_EVAL_CONTAINER_BIN` はエンジンを固定します（`docker` / `podman`。既定は docker を
優先し、なければ podman）。`--preflight-only` はモデル呼び出しを使わずにコンテナ経路全体
（イメージ取得・verifier ビルド・GOLD 自己チェック）を検証します。採点実行には
`MAIN_LLM_API_KEY` が別途必要です。podman ではタスク／verifier コンテナを
`--http-proxy=false` で作成し（podman はホストのプロキシを全コンテナに注入するため、
死んだプロキシがあると benchmark 自身の localhost テストが落ちます）、verifier は
`--network none` でビルドします（WSL2 には nftables がなく、ビルド時の bridge を作れません）。

`SHERRY_EVAL_SLIM_PROMPT=true` はセッションのバインド時に（`StateKey.WORKSPACE_SKIP_SKILLS`
経由で）キャッシュ済みシステムプロンプトからスキル索引と `## Skill References` ブロックを
外します。ベンチマークのタスクが使わないスキル説明の分を払わずに済み、ペルソナとファイル
参照ブロックは残ります。読み取りはバインド時の一度だけで、読み取り失敗時はスキル索引を
残します（fail-open）。製品側の挙動には影響しません。

各実行は `evals/results/deepswe/<run_id>/` に `eval_report.json` とタスクごとの diff を
書き出します。ディレクトリは gitignore され、この wiki には安定した結論だけを残します。

## harness が強制するもの

DeepSWE は実際のメインエージェントを動かすため、harness はルールを提示したうえで
**検証**します。プロンプトを信じるだけではありません。

- **オーケストレーションゲート** — ファイル編集や子エージェントの spawn の前に、
  `todo` と TaskFlow の flow 1 つ（`taskflow` の `action="plan"`）が必要です。
  満たさない場合、変更系ツールはルールを返します。カウンタは**セッションごと**に分かれます
  （1 つの suite が同一プロセスで全タスクを実行するため）。セッションは**グラフの state** から
  解決します：製品は `input={"session_id": …}` でグラフを呼び、`runtime.context` は空のまま、
  `thread_id` はチェックポインタ用の整数ハッシュで session id ではありません。前のタスクの
  計画が次のタスクを解錠することはなく、読み取り専用の `todo` は計画と見なしません。子エージェントは集計
  のみでゲート対象外です（セッションローカルな `todo` を持つことはありますが、`taskflow` は持たないため）。使用量はツール別に
  集計され、`orchestration_compliant`（およびタスクごとの `orchestration_gate`）として
  報告されます。
- **受け入れチェックリスト** — タスク文の判定可能な条項（*must* / *raise* / *reject* /
  *only* / *charset* などの規範語）を番号付きチェックリストにしてプロンプトへ入れ、
  ゲートが各子エージェントの `sessions_spawn` タスクにも追記します。
  これにより子エージェントは計画への同意ではなく、条項ごとの PASS/FAIL で応答します。
  TaskFlow dispatch はさらにチェックリストの後ろに **Edge-Case Audit** を追加します：
  各条項について制限/部分的な設定、デフォルト/空入力、順序/スコープ終端の相互作用、
  カウンター/状態分類を検証し、リポジトリのテストを変更せず `/tmp` の一時スクリプトを使い、
  最終 diff を確認して正確なコマンド/出力を報告します。
- **プラン継続** — 本番の自動ターントリガはサーバーの hook なので、harness が自ら
  駆動します。各ターン後にサンドボックスのプラン registry を**このセッションに限定して**
  読み（registry は 1 回の run の全タスクで共有されるため、スコープなしの読み取りでは
  前のタスクの未完了プランが次のタスクを駆動してしまいます）、未完了項目がある間は
  上限付きの `[PLAN CONTINUATION]` ターンを送ります（最大 3 回）。diff が変わらない
  継続は即座に停止します（`no_progress_stop`）。
- **プロバイダ中止** — **終端**の provider エラー（`insufficient_balance`、`invalid_api_key`、
  401/402/403）が 2 タスク連続で出たら suite を停止します。残りのタスクは起動されず、
  レポート行は「失敗」ではなく `not_run` になります。429/タイムアウトでは発動しません。
- **無効な実行** — キャンセルされたターン（ドライバが `stopped` フレームを受けた）、harness
  自体の失敗、reward を出さなかった verifier、そして verifier 産物自身のタイムスタンプが
  今回の採点より前である場合、タスクは `invalid_run`（`failure_kind` は `cancelled` /
  `harness` / `stale_verifier`）となり `resolve_rate` から除外されます。いずれもエージェントに
  ついて何も語りません。ローカルの単一ターンドライバはさらに「flow が未完了のまま終了」を
  `flow_incomplete` として報告します。
- **レポート項目** — `orchestration`（ポリシー、タスク別カウント、ゲートカウンタ、
  `reviewer_checklist_injections`、`compliant`/`violating`/`not_run` の各リスト）、タスクごとの
  `orchestration_gate` と `acceptance_checklist`、`continuations`、`no_progress_stop`、
  `patch_bytes` + `changed_paths`（**バイナリも含む**。巻き込まれたビルド産物は
  `large_patch_files` にも載る）、経験抽出の `attempted`/`fired`/`produced`
  （`produced` は auto-skill ツリーが実際に変わったことを意味します。汎用化不可と判定された
  スキップは snapshot hash を記録しますが何も書きません）、
  そして verifier の判定。`aggregate` は `resolve_rate`（有効実行のみ）と
  `resolve_rate_all`、`not_run` の一覧を併記します——実行されなかったタスクは成功でも失敗でも
  ありません。常設の `tool_batching` ブロックは、各タスクの `tool_calls` 配列サイズ分布と
  `patch_file` の複数ファイル patch 呼び出し数を記録し、run 全体の集計も同じフィールド名です。

`--timeout` は**ドライブ全体**の予算です。最初のターンも各継続ターンも同じ期限から消費し、
残りが足りないターンは開始しません（レポートの `deadline_hit`）。キャンセルされたターンは
`cancelled`（無効）として報告されますが、その provider 呼び出しは期限を超えて残る可能性が
あります——強制終了はありません（削除済みの `--local` モードの worker プロセス強制終了が
修正の参考）。

## タスク 1–14 の実測

ディレクトリ順の最初の 14 タスクを、2026-11-22 のコンテナ実行
（`20261122_044351` … `20261122_191618`）で測定した（タスク 13 の行は
2026-12-23 の resolved 再実行 `20261223_232809` で更新）。「最良」はそのタスクの
最も良い実行であり、`F2P` は benchmark の fail-to-pass 集合、`P2P` は緑を
保たねばならない pass-to-pass 回帰集合、編排（オーケストレーション）は
`todo` と TaskFlow の flow の両方を使ったことを示す。

| # | タスク | 言語 | 最良 F2P | P2P | 実時間 | 編排 |
|---|---|---|---|---|---|---|
| 1 | abs-module-cache-flags | Go | **20/20 — resolved** | 3/3 | 3243 s | ok |
| 2 | abs-stepped-slices | Go | 5/6 | 6/6 | 1859 s | ok |
| 3 | actionlint-action-pinning-lint | Go | **55/55 — resolved** | 145/145 | 446 s | VIOLATED（flow なし）|
| 4 | adaptix-name-mapping-aliases | Python | 38/44 | 2738/2738 | 1608 s | ok |
| 5 | aiomonitor-task-snapshots-diff | Python | 51/53 | 8/8 | 2241 s | ok |
| 6 | anko-default-function-arguments | Go | 0/2 | 119/119 | 1468 s | VIOLATED（flow なし）|
| 7 | anko-typed-variable-bindings | Go | 7/9 | 94/94 | 787 s | ok |
| 8 | arcane-drift-detection-baselines | Go | **82/82 — resolved** | 2/2 | 2072 s | ok（todo 66）|
| 9 | arktype-json-schema-refs-dependencies | TypeScript | 23/25 | 1679/1679 | 2147 s | ok |
| 10 | awilix-async-container-initialization | TypeScript | 19/24 | 162/162 | 870 s | ok |
| 11 | bandit-incremental-cache-control | Python | 79/88 | 275/275 | 1989 s | ok |
| 12 | bandit-interprocedural-taint-checks | Python | 65/66 | 293/293 | 949 s | ok |
| 13 | bandit-structured-nosec-directives | Python | **69/69 — resolved** | 282/282 | 983 s | ok |
| 14 | boa-hierarchical-evaluation-cancellation | Rust | 0/17 | 7/7 | 2196 s | ok |

この表が示すこと：

- **14 タスク中 4 タスクが resolved**（29%）。さらに 4 タスクは数項目差
  （12: 65/66、5: 51/53、9: 23/25、11: 79/88）。
- **F2P は二値ではなく勾配**である。部分点は「機能の大半を実装した」と
  「何もしなかった」を分離する。resolved の 1 ビットでは両者が混ざる。
- **予算は個別の修正より重要**。同じモデルで、タスク 1 は 1800 s のターン予算では
  9/20、7200 s では 20/20 だった。時間切れの時点でも進捗していた。
- **VIOLATED の 2 行は実記録**。タスク 3 と 6 は `terminal` だけで作業しており、
  当時はシェルツールが編排ゲートの対象外だった。
- **タスク 13 は 2026-12-23 に解決**（`20261223_232809`）：F2P 69/69・P2P
  282/282。製品側の境界ガイダンス修正による。
- タスク 10–13 の初回は実行されていない。provider が HTTP 402（残高不足）を返し、
  各タスクは約 20 秒・ツール呼び出しゼロで失敗した。これは provider 障害であり、
  モデルの結果ではない。
- タスク 14 の初回は harness 失敗（16.9 秒）で、再実行は正常だった。現在は単発の
  イメージ取得失敗を再試行し、スイープ全体を中止しない。

## 結果

- [DeepSWE](../../evals/deepswe/README.md) —— ローカルモードの結果と失敗分析は
  `evals/deepswe/RESULTS.md`。
