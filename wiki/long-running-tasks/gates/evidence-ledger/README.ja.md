# 📋 エビデンス台帳 — 検証監査トレイル

[English](README.md) · [中文](README.zh.md) · [한국어](README.ko.md) · **日本語**

> SQLite の監査トレイル。エージェントが実行したすべての検証コマンド（テスト・リント・ビルド）を記録し、読み取り時に各結果がまだ有効かを導出します — これにより、検証なしで「完了」を主張するサブエージェントや TaskFlow を完了ゲートが拒否できます。

エビデンス台帳はすべての完了境界で一つの問いに答えます：**「エージェントは自分の作業を検証したか、その検証はまだ有効か？」** 古さのフラグを保存せずにこれを実現します — イベント行は不変で、鮮度は読み取り時に検証行とファイル編集イベントの順序から計算されます（保持期間は古い行を削除するだけで履歴を書き換えません）。

**ソースコード:** `agent/tools/pub_base/evidence_ledger.py`（ストレージ + 導出）、`agent/tools/pub_base/evidence_recorder.py`（プロデューサー）、`agent/tools/pub_base/regression_gate.py`（finish 時再検証）、`agent/tools/taskflow/evidence_collector.py`（リーダー/コンシューマー）、`config/features/agent_side/evidence_ledger.py`（分類）、`config/features/agent_side/evidence_cross_session.py`（クロスセッション + 回帰ゲートスイッチ）。

---

## 仕組み

```
terminal / python_repl がコマンドを実行
  │
  ├─ 分類："pytest" にマッチ → kind=test、"ruff" → kind=lint など
  │        （分類は EVIDENCE_LEDGER["verify_commands"] に定義）
  │        マッチしないコマンドは黙って無視
  │
  ├─ record_verification_evidence()
  │    └─ SQLite の行を 1 つ挿入: {kind, command, exit_code, status, output_snippet, sandboxed, modified_files, session_id, timestamp}
  │
  └─ その後: write_file / patch_file がソースファイルを編集
       └─ mark_evidence_stale(file_path, session_id) + record_file_edit()
            └─ SQLite の行を 1 つ挿入: {event:"stale", file_path, session_id, timestamp}
                 │
                 └─ 読み取り時: collect_evidence_summary()
                      ├─ evidence 行が [stale] になるのは、より後の stale イベントの file_path が
                      │   その行の modified_files に一致（完全一致またはディレクトリ接頭辞）するか、command 内のパストークンに一致する場合
                      ├─ 方向が重要: evidence より前の stale = 新鮮（再検証済み）
                      └─ 返す: "  [pass] test: `pytest foo.py`\n  [FAIL] lint: `ruff .` [stale]"
```

**Changed-path スナップショット（B'）。** `write_file` / `patch_file` は `EvidenceLedger.record_file_edit()` も呼び、そのセッションで編集したパスを蓄積します（重複排除、上限 `EVIDENCE_LEDGER["changed_paths_limit"]` = 200。**検証ごとにリセットしない**ため、同じ編集の後の lint と test が同じスナップショットを共有します）。記録時にセッションの project root へ正規化します: `./a.py`、`a/../a.py`、root 内の絶対パスはすべて `a.py` になり、root 外の絶対パスは絶対のままです。検証コマンドの記録時に現在のリストが evidence 行の `modified_files` にコピーされます。その後そのいずれかのファイルへの書き込みは、コマンドがそのファイルを名指ししていなくても evidence を無効化します。

**クロスセッション伝播。** ファイル書き込みはまず書き込み側セッションをマークします。`EVIDENCE_CROSS_SESSION_STALENESS["enabled"]` が true のとき、`EvidenceLedger.mark_stale_for_path_all_sessions()` が他のセッションの evidence 行から、`modified_files` が編集パスをカバーするもの（完全一致またはディレクトリ接頭辞）、または command がパストークンとして名指すもの（`shlex` の語。旧行も対象）を探し、影響を受ける各セッションの下に `scope="cross_session"` の stale 行を 1 行ずつ追加します。裸の部分文字列は一致しないため、`a.py` が `bla.py` を stale にすることはありません。`source_session` は書き込み側を記録し、`max_sessions_scan` は走査数を制限し、`exclude_self` は既に個別マーク済みの書き込み側を飛ばします。読み取り側の導出は変更不要です——ブロードキャスト行は影響を受けるセッション自身の行順に入るためです。

**Finish 時の再検証。** `taskflow(action="finish")` の evidence_reconciliation は最初に `regression_gate.reverify_flow_evidence()` を呼びます: flow の各セッションの passed コマンドを重複排除して 1 回ずつ再実行し（allowlist の実行ファイル、シェルなし、`max_reverify_commands` とコマンド単位タイムアウトで制限）、作業ディレクトリは flow のプロジェクトルートです。成功したら stale/broken だったコマンドに `unmark` を追加し、失敗したら `broken` を追加します。これは変更されたソースファイルを stale 行が名指ししていなくても A のテストコマンドを再実行するため、クロスファイル import 破壊を検出できる唯一の経路です。ステップは `file_deps` を宣言でき、他のステップの書き込みがそのいずれかに触れた場合、`prioritized_sessions()` がそのステップのコマンドを `max_reverify_commands` 上限より前に移動します（`file_deps_mode="prioritize"`、既定）。オプトインの `file_deps_mode="filter"` は宣言が命中したセッションだけを再実行します——安価ですが、未宣言ステップの破壊を見逃す可能性があります。

**検証ツール許可リストは設定可能です。** 再実行されるのは、最初のプロセスが既知のテスト/lint/ビルド/型チェックツールであるコマンドだけであり、その集合はコード既定値 + `sherry.jsonc` の `regression_gate_allowed_executables` です（`yolo_deny_paths` と同じ list-setting パターン：既定値は消費側が持ち、ユーザーの項目は呼び出しごとにマージされるため、編集は再起動なしで次回の再実行から効きます）。gradle / maven / dotnet / rspec / swift を使うユーザーは**実行ファイル名**を追加するだけで、コードは触りません。シェルメタ文字の拒否・コマンド上限・コマンド単位タイムアウトは不変で、このリストを読むのはこの再検証ゲートだけです——サブエージェントが**記録**できるコマンドは別の面です。システム設定 → アプリ設定パネルが `GET|PUT /sherry-config/list/regression_gate_allowed_executables` 経由で編集し、このエンドポイントは登録済みの list キーだけを受け付け、各項目を検証します（小文字・シェルメタ文字なし・長さ上限）。組み込み既定値はそこから削除できません。

---

## ストレージ

**ファイル:** `src/data/registry.db` (`evidence_events` table)（`config.path.resolve_evidence_ledger_path` で解決）

| 項目 | 値 |
|------|----|
| 形式 | SQLite テーブル `evidence_events`；WAL モード + `busy_timeout=5000` |
| 範囲 | リポジトリ全体（全セッションで共有） |
| 可変性 | 行は INSERT のみで UPDATE されない。保持期間が古い行を削除する（age TTL / セッション上限 / 全体上限） |
| セッション分離 | インデックス付き `session_id` に対する `WHERE session_id = ?`。行は SESSION key（メインセッション id、または子の `agent:{agent}:subagent:{uuid}`）を持つ |
| flow スタンプ | `evidence_events.flow_id`（`idx_evidence_flow` で索引）。TaskFlow ステップの子は spawn 時にスタンプし、creator セッションは flow の作成/再開/更新時にスタンプされ、finish 呼び出し中にも一時スタンプ（終了時に元の値へ復元）されるため、creator 自身の検証行もその flow に属する。stale/broken/unmark 行は対象セッションのアクティブ flow を継承する。`NULL` = TaskFlow 範囲外 |
| ファイル編集メモリ | 同じ DB の `verification_state(session_id, changed_paths_json, last_edit_at)`。セッションごとに上限、session/孤児クリーンアップで削除 |
| 複数キー読み取り | `read_for_keys(keys)` は 1 回のインデックス付き `IN` クエリで取得し、各キーの挿入順を保つ。`read_for_flow(flow_id)` は flow 索引で 1 フローの行を読む（古さは 1 セッションの行順序内で導出） |
| 並行性 | WAL により読み書きが重なり、書き込みは `busy_timeout` で再試行 |
| ファイル不在 | `read_all()` は `[]` を返す。ディレクトリは初回アクセス時に作成 |

DB は意図的にリポジトリ全体に置かれ、セッション単位ではない。同じ計画を検証する複数セッションで共有される監査トレイルである。

### 保持期間とパージ

`EVIDENCE_LEDGER` がポリシーを持つ：`pruning_enabled`（既定 true）、`max_age_days`（30）、`max_events_per_session`（100）、`max_total_events`（10 000）。プルーニングは遅延実行で、各 `append` の INSERT 後に 3 層の DELETE を走らせる。失敗しても直前に記録した行は失われない。セッション削除は `purge_session`（evidence と `verification_state` にそれぞれ `DELETE WHERE session_id = ?`）を呼び、boot の孤児 sweep は `purge_orphans(known_sessions)` を呼ぶため、通常のクリーンアップ経路を迂回して削除されたセッションの evidence と changed-path 状態も消える。`changed_paths_limit`（200）がセッションごとのファイルリストを制限します。`purge_on_session_delete` / `purge_on_boot_sweep` が明示削除を制御し、`pruning_enabled=false` は遅延保持期間だけを無効化する。

---

## プロデューサー（何が記録されるか）

### 1. Terminal & Python REPL — 自動記録（常時オン）

すべての `terminal` と `python_repl` 呼び出しは、**すべての**終了パス（成功・非ゼロ終了・タイムアウト・キャンセル・例外）で `record_verification_evidence()` を経由します。レコーダーは:

1. `classify_verification_command()` でコマンドを分類 — `EVIDENCE_LEDGER["verify_commands"]` に対する小文字部分文字列マッチ:
   ```python
   "verify_commands": {
       "test": ["pytest", "jest", "vitest", "cargo test", "go test", "npm test"],
       "lint": ["ruff", "eslint", "flake8", "pylint", "clippy"],
       "build": ["cargo build", "npm run build", "make", "cmake"],
       "typecheck": ["basedpyright", "mypy", "tsc", "pyright"],
       "format": ["ruff format", "prettier", "black"],
   }
   ```
   どのパターンにもマッチしないコマンドは黙って無視されます（行は書かれない）。

2. 結果文字列から `exit_code` を導出（"Exit code N" / 失敗プレフィックスの正規表現マッチ）。
3. `status` = exit_code が 0 のとき `"passed"`、それ以外は `"failed"`。
4. `output_snippet`（先頭 500 文字）と `sandboxed` フラグを含む行を追記。
5. セッション状態レジスタから `StateKey.FLOW_ID` を読み、行の `flow_id` にスタンプする。メイン/非 TaskFlow セッションでは `NULL` のまま。

**Fail-open:** すべてのレコーダーは自身のエラーを飲み込む — 台帳の書き込みがツールを壊すことはない。

### 2. ファイル編集 — stale イベント

`write_file` と `patch_file` は `@invalidates_evidence(path_arg="file_path", session_arg="session_id")` でデコレートされています。デコレータは `finally` ブロックで実行されるため、**すべての**結果（成功・エラー文字列・例外送出）が `{"event": "stale", "file_path": "..."}` 行を追記し、`EvidenceLedger.record_file_edit()` を呼びます。クロスセッションスイッチがオンの場合、同じ呼び出しが、`modified_files` がそのパスをカバーする（完全一致またはディレクトリ接頭辞）か、command がパストークンとして名指す他の各セッションにも stale 行を追加します。

### 3. サブエージェントワークスペースマージ — stale イベント

子の隔離ワークスペースが親セッションにマージバックされるとき、`workspace_merge._mark_merged_paths_stale()` は適用/作成/削除されたすべてのパスに対して**親**セッション id で `mark_evidence_stale_for_paths()` を呼び出します。親のそれらのファイルに対する以前の検証は無効になります。

---

## 行スキーマ

### 検証エビデンス行

```json
{
  "kind": "test",
  "command": "pytest tests/test_foo.py",
  "exit_code": 0,
  "status": "passed",
  "output_snippet": "===== 3 passed in 0.42s =====",
  "sandboxed": true,
  "modified_files": ["src/alpha.py"],
  "session_id": "agent:main:session:abc-123",
  "flow_id": "plan-4f7c2a91d0",
  "timestamp": "2026-10-15T08:30:00.123456+00:00"
}
```

### Stale イベント行

```json
{
  "event": "stale",
  "file_path": "src/foo.py",
  "session_id": "agent:main:session:abc-123",
  "timestamp": "2026-10-15T08:31:00.654321+00:00"
}
```

クロスセッション行は 2 つの任意フィールドを追加で持ちます: `"scope": "cross_session"` と `"source_session": "<書き込み側 session id>"`。これらを持たない行は従来の per-session マークです。

`broken` と `unmark` も同じ追記型です: `broken` は `command`、`exit_code`、`output_snippet`、`scope="regression_gate"` を持ち、`unmark` は `command` と `scope` を持ちます。どちらも過去の行を書き換えません。

---

## 古さの導出

古さは**読み取り側で導出**され、フラグとして保存されません。ルール:

> evidence 行が stale になるのは、**より後の** stale イベント（追記順序でインデックスが大きい）が名指す `file_path` がその行の `modified_files` 集合に含まれるか、そのいずれかのファイルのディレクトリ接頭辞であるか、command が実パスのトークンとして名指す場合。`modified_files` のない旧行は同じトークン単位の command マッチを使います——部分文字列ではありません。

```python
def derive_evidence_state(records, index):
    row = records[index]
    command = str(row.get("command") or "")
    modified = row.get("modified_files") or []
    broken = stale = False
    for later in records[index + 1:]:
        event = later.get("event")
        if event == "unmark" and later.get("command") == command:
            broken = stale = False
        elif event == "broken" and later.get("command") == command:
            broken = True
        elif event == "stale":
            path = str(later.get("file_path") or "")
            if modified:
                stale = stale or (
                    path in modified
                    or _path_covers_modified(path, modified)
                    or _command_references_path(command, path)
                )
            else:
                stale = stale or _command_references_path(command, path)
    return broken, stale
```

重要なポイント:

- **方向が重要:** **より後の** stale イベントだけが**より前の** evidence 行を無効化します。evidence より前の stale イベントは、ファイルが編集された後に再検証されたことを意味し、検証は新鮮です。
- **新行の正確な集合:** `file_path in modified_files`、modified ファイルのディレクトリ接頭辞、または command の実パストークン。コマンドが名指ししないソースファイル（`pytest tests/test_beta.py` + `alpha.py` への書き込み）と、A が書いていないテストファイルを捕まえ、旧来の部分文字列誤報（`feature.py` vs `test_feature.py`）を避けます。
- **旧行のフォールバック:** 旧行にはスナップショットがないため、command 内の `shlex` パストークンのみに一致します——`file_path in command` の部分文字列ルールは廃止されました。
- **パス正規化:** 蓄積パスと stale イベントの両方を書き込み側セッションの project root に対して正規化します（`./`、`..`、root 内絶対 → project-relative、root 外絶対は絶対のまま）。文字列正規化であり、シンボリックリンクは解決しません。異なる session root は統一されません。
- **セッショングループ:** `SessionEvidenceLedger.list_records()` は `session_id` でフィルタリングし、導出は 1 つのセッションの行順の中だけで比較します。したがってクロスセッションの無効化は、影響を受けるセッション自身のグループに**書き込まれ**（セッションごとに 1 行）、書き込み側のグループには残りません。
- **Broken と unmark:** 同じ `command` のより後の `broken` イベントは `[broken]`（再検証で失敗）として描画され、同じ `command` のより後の `unmark` は `[stale]` と `[broken]` の両方を消します。`evidence_ledger.py` の `derive_evidence_state()` が唯一の実装で、`[broken]` は `[stale]` より優先されます。

---

## エビデンスサマリー形式

`collect_evidence_summary(session_key=None, flow_id=None)` は複数行の文字列を返します（エビデンス行がない場合は `None`）。`flow_id` を渡すと、そのフローでスタンプされた行だけを読みます。`taskflow_finish` は `flow_id` のみを渡します。flow コンテキストを持たない呼び出し元はセッションキー集合を渡せます:

```
  [pass] test: `pytest tests/test_foo.py`
  [FAIL] lint: `ruff check .`
  [pass] build: `npm run build` [stale]
  [?] test: `pytest bar.py`
```

1行の形式: `  [{icon}] {kind}: \`{command}\`{stale_tag}`

| 構成要素 | ソース |
|---------|--------|
| Icon | status が passed のとき `"pass"`、failed のとき `"FAIL"`、不明のとき `"?"` |
| Kind | 検証カテゴリ: test / lint / build / typecheck / format |
| Command | 実行コマンド文字列、バッククォートで囲む |
| ステータスタグ | `derive_evidence_state()` が broken なら `" [broken]"`、そうでなく stale なら `" [stale]"` |

ジャッジのプロンプトと `_first_turn_self_evident` はこのレンダリング済みサマリーを消費しますが、完了ゲートは部分文字列検索をしません：`taskflow_finish` と `SubagentCompletionDrainMiddleware` は同じ構造化行に対して `collect_evidence_state()` を呼ぶため、コマンド文字列にリテラルで `FAIL` や `[stale]` が含まれていても失敗/古い行と誤認されません。失敗行と broken 行は常にブロックし、stale 行はフローに新しい合格行がなく、それを上書きできないときだけブロックします。

---

## コンシューマー — 3つのゲーティングレベル

### レベル 1: ステップごと（CompletionJudge——この台帳は読まない）

廃止された step judge は証跡台帳を読まなくなりました。CompletionJudge が統一完了ゲートです：`evidence_collector.py::verify_step_evidence` を通じて決定的な handoff 事実確認（宣言ファイル、データソース宣言、`failed_branches` のツール引数証跡、`expected_evidence_chain` カバー、`allowed_paths` 境界（`project_root` 外への terminal 書き込みの参考情報を含む））を実行し、この台帳を消費する代わりにそれを行います。硬い矛盾なら LLM を呼ばずに `FAILED` とフィードバックを直接返します。基準を持つステップでは `taskflow(action="resume")` が `run.completion.judge_verdict` / `judge_feedback` を読みます（`done` は通過、`failed` は `COMPLETION_JUDGE["max_retries"]` まで再試行、欠落 / `continue` / `drifted` は `on_judge_error` に従う）。この台帳は下記 Gate C の `evidence_reconciliation` の決定的入力として残ります——レベル 3 を参照。

### レベル 2: サブエージェントごと（completion judge + drain gate）

- **Completion judge スキップ:** goal-loop の最初のターンで、`_first_turn_self_evident(result_text, evidence_summary)` がチェック: result が非空 + 少なくとも1つの `[pass]` + `FAIL` なし + `[stale]` なし + `[broken]` なし → **judge 呼び出しをスキップ**、auxiliary LLM 呼び出しを1回節約。
- **Completion judge プロンプト:** スキップされない場合、`judge_completion()` がプロンプト内でエビデンスサマリーを受け取ります。
- **Drain gate:** `SubagentCompletionDrainMiddleware`（親側 `before_model`）がサブエージェント完了メッセージのドレイン時に構造化エビデンスをチェック。エビデンスなし、失敗/broken 行、または新しい合格行のない stale 行 → `[GATE] Completion blocked: verification evidence missing or failing` ブロッキングメッセージを注入。

### レベル 3: フローごと（taskflow(action="finish") evidence_reconciliation）

TaskFlow が DONE に遷移する前、evidence_reconciliation は `flow_id` だけでそのフローの行を読みます。ステップの子は spawn 時にスタンプされ、creator セッションはフローがアクティブな間スタンプされ（finish 呼び出し中はさらに一時スタンプ）、stale / broken / unmark イベントは対象セッションの flow コンテキストから自動スタンプされます。フロー状態の creator key は `agent:main:session:<id>` ですが証跡行は裸の session id を使うため、finish ゲートが key を正規化します。flow スコープの読み取りが空のとき（再起動でインメモリの flow スタンプが消えた場合など）、evidence_reconciliation はフロー自身のセッション（ステップ子 + creator）にフォールバックし、セッション全体には広げません。それらの行も空のときだけ通過します:

| 条件 | 結果 |
|------|------|
| 構造化エビデンスに失敗行がある | 拒否: "failing verification evidence" |
| 構造化エビデンスに broken 行がある | 拒否: "confirmed regression (a re-verified command now fails)" |
| 構造化エビデンスに stale 行があり、新しい合格行がない | 拒否: "stale evidence (code changed since last verification), re-run verification commands before finishing" |
| stale 行と新しい合格行が共存する | 通過（歴史的な stale 行は上書き済み） |
| エビデンスなし（空で読める台帳） | 通過 |
| collector / 台帳が読めない | 拒否：「検証エビデンス台帳を利用できない」— `evidence_unavailable` として記録 |
| それ以外 | 通過 |

ゲート順序: A（DAG 完全性）→ B（未解決ステップなし）→ C（エビデンス）→ E（読み取り専用ライトフォークによるゴール判定）。

---

## 設計原則

1. **プローブ境界では fail-open。** すべてのレコーダーは自身のエラーを飲み込み、回帰リプレイと Phase 2 フォークはエラー時に「通過/非違反」を返す。Phase 1 の証跡**読み取り**は意図した例外で、読めない collector は `evidence_unavailable` として完了を拒否する。
2. **不変イベント行 + 読み取り時導出。** 記録済みの行は UPDATE されない。古さは読み取り時に行情報から計算される。保持期間は古い行を DELETE することがある（age/セッション/全体上限）が、履歴を書き換えない。reader は残存する行順序から鮮度を計算する。
3. **パス参照、コンテンツではない。** 台帳はコマンド文字列と出力スニペット（500文字）を記録し、ファイル内容は記録しない。*何を検証したか*と*通過したか*を記録し、*ファイルに何が含まれていたか*は記録しない。
4. **自動記録は常時オン、2 つの派生層はスイッチ可能。** 分類にマッチするすべての terminal/python_repl 呼び出しが行を書き、すべてのファイル編集が書き込み側セッションをマークします（オン/オフスイッチなし）。クロスセッションのブロードキャスト（`EVIDENCE_CROSS_SESSION_STALENESS["enabled"]`）と finish 時の再検証（`EVIDENCE_REGRESSION_GATE["enabled"]`）がゲートされた層で、既定は両方オンです。オフにすると台帳スキーマを変えずに従来の動作へ戻ります。
5. **現在のスキーマのみ。** `_SCHEMA` が完全なテーブル・索引・`verification_state` を一度に作成します。増分マイグレーション、旧 JSONL インポート、スキーマバージョン表はありません。古いデータベースはその場で収束されません。
