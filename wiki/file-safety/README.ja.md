# 🛡️ ファイル書き込みの安全性

[**English**](README.md) · [**中文**](README.zh.md) · [**한국어**](README.ko.md) · [**日本語**](README.ja.md)

> 同時に書き込む者——メイン Agent、最大 8 体のサブ Agent、そして同じプロジェクト上で動く 2 つ目の Sherry プロセス——が互いの編集を静かに破壊するのをどう止めるか：アトミック書き込み、二層 CAS、プロセス内のパス単位ロック、プロセス間 `flock`、`write_file` の読み取り先行ライセンス、そしてロックの下でマージされる任意参加の隔離ワークスペース。

情報源：`agent/tools/pub_base/atomic_write.py`、`agent/tools/pub_base/path_lock.py`、`agent/tools/pub_base/file_lock.py`、`agent/tools/pub_base/read_state.py`、`agent/tools/file_tools/write_file.py`、`agent/tools/file_tools/read_file.py`、`agent/tools/file_tools/patch_file.py`、`agent/tools/subagent/isolation/`、`agent/tools/subagent/announce/workspace_merge.py`、`agent/tools/code_intel/symbol_diff.py`。本書のすべての定数はそのコードに対して確認済み。

## 目次

- [概要](#-概要)
- [各レイヤー](#-各レイヤー)
  - [1. アトミック書き込み](#1-アトミック書き込み)
  - [2. 二層 CAS](#2-二層-cas)
  - [3. パス単位ロック](#3-パス単位ロック)
  - [4. 残留ファイルの掃除](#4-残留ファイルの掃除)
- [読み取り先行ライセンス](#-読み取り先行ライセンス)
- [マルチファイル patch モード](#-マルチファイル-patch-モード)
- [行セレクター、検索モード、書き込み時フォーマット](#-行セレクター検索モード書き込み時フォーマット)
- [Shadow git チェックポイント](#-shadow-git-チェックポイント旧-git-準備ゲートは廃止)
- [隔離サブエージェントワークスペース（git worktree）](#-隔離サブエージェントワークスペースgit-worktree)
- [サブエージェントの書き込み範囲（`writable_dirs`）](#-サブエージェントの書き込み範囲writable_dirs)
- [代替案と実測](#%EF%B8%8F-代替案と実測)
- [リソースファイルとエンコーディング](#%EF%B8%8F-リソースファイルとエンコーディング)
- [境界](#-境界)
- [テスト](#-テスト)
- [ファイルマップ](#%EF%B8%8F-ファイルマップ)

## 🎯 概要

すべてのファイルツールはすべてのサブ Agent と同じプロセスを共有し、ツールはプロセス単位のシングルトンです——つまり「同じパスに 2 人の書き手」は例外ではなく日常です。保護がなければ障害は静かです：後から書いた者が先の編集を上書きし、どちらも成功を報告する。読み手は書きかけのファイルを掴む。書き込み途中のクラッシュは対象を切り詰める。

7 つの仕組みが、書き込みが出会う順にこれへ答えます：

1. `file_write_lock`——パス単位の `threading.Lock`、続いてプロセス間 `flock`。
2. `atomic_write_text_no_follow`——同一ディレクトリの一時ファイル、`fsync`、モード保持、`os.replace`。
3. `patch_file` の二層 CAS——読み取り時のフィンガープリントと、`replace` 直前に再表明される `expected_revision`。
4. `write_file` の読み取り先行ライセンス——既存ファイルを上書きできるのは、それを読んだセッションだけ（後述の専用節）。
5. `sweep_stale_temp_files`——`kill -9` の置き土産は、そのディレクトリへの次の書き込みが掃除する。
6. 隔離サブエージェントワークスペース——任意参加の git worktree。変更はロックの下でマージされ、衝突は報告される。
7. Shadow git チェックポイント——各ターンの最初の書き込みでプロジェクトをグローバルな `APP_HOME/checkpoints/store` にスナップショットし、ユーザーの `.git` には触れません。

## 🧱 各レイヤー

### 1. アトミック書き込み

`atomic_write_text_no_follow`（およびその下のバイト版 `atomic_write_bytes_no_follow`）は、対象と同じディレクトリの `.sherry-tmp-*.swp` に書き込み、`fsync` し、対象のモードを写し——スクリプトの実行ビットは生き残らねばなりません——`os.replace` で据えます。したがって読み手が見るのは古い内容か新しい内容だけで、破れたファイルは決して見えず、書き込み途中のクラッシュでも対象は切り詰められません。

意図的な 2 つの端：

- パスの**すべての構成要素**でシンボリックリンクを拒否します：`_open_no_follow` は `/` から `O_NOFOLLOW` + `dir_fd` で親ディレクトリを段ごとに開き、一時ファイル・`os.replace`・インプレースのフォールバックはすべて同じ検証済みの親 dir fd を使います。検証後にディレクトリをシンボリックリンクへ差し替えても、読み取りや書き込みをリダイレクトできません（中間リンクは Linux では `ENOTDIR` になることがあります）。よってこのヘルパーは `pub/func/atomic_replace.py` を再利用できません——あちらは意図的にリンクを辿ります。
- ファイルシステムが rename を拒む場合、ヘルパーはその場書き込みへ降格します——可用性を原子性より優先し、WARNING で記録します。

### 2. 二層 CAS

`patch_file` はファイルを読み、あいまい一致を行い、それから二度検証します：読み取り時のフィンガープリント（`mtime_ns` + `size`、内容ハッシュの免除付きなので無意味な `touch` は衝突になりません）と、アトミック書き込みが `os.replace` の直前に再表明する `expected_revision`（`mtime:<整数ミリ秒>:size:<バイト>`）。他の誰かによる変更は上書きされず、「読み直して再試行」エラーとして拒否されます。

検証から書き込みまでの窓はゼロではなく、本書もそう主張しません。ファイルシステム水準のトランザクションを前提にせず縮められる最小の間隔まで狭めてあります。

### 3. パス単位ロック

`path_lock.py` は参照カウントされた `threading.Lock` のレジストリ——解決済みパスごとに 1 つ——を保ち、読み・変更・書きのサイクル全体を包みます。これによりこのプロセス内の 2 体の Agent は競合せず直列化します。`file_lock.py` が続けてプロセス間の半分を加えます：`src/data/locks/` 配下の sidecar ファイルへの勧告的 `flock`、タイムアウトは `FileBusyError`（ハングではなく、対処可能なエラー）を返します。

人を驚かせる規則が 1 つ：**ロックファイルは決して削除しない。** ロックは inode に載っているため、sidecar を `unlink` すると——古びて見えても——次の書き手は新しいファイルを作り、誰も排除していないロックを取ります。実測では両方の保持者が同時に臨界区間へ入りました。0 バイトの sidecar は不活性で、保持者が死ねばカーネルが `flock` を解放するので、実装すべき死の持ち主プロトコルは存在しません。

`terminal`、`python_repl`、ast-grep の書き換えはサブプロセスで動き、いかなるロックも取りません：それらを捕まえるのは CAS であり、この境界は意図的です。

### 4. 残留ファイルの掃除

一時ファイルの作成から replace の間にハードキルされた場合だけ、`.sherry-tmp-*.swp` が残り得ます。他のすべての失敗経路はそれを unlink します。同じディレクトリへの次の書き込みが 1 時間を超えた残留を掃除します（`sweep_stale_temp_files`）：生きた書き手の一時ファイルは数秒の寿命しかなく、年齢しきい値はまさにそれと距離を取るためのものです。掃除は決して例外を投げません——ディレクトリを読めない走査が、それが先行する書き込みを失敗させてはならないからです。

## 🧩 マルチファイル patch モード

`patch_file` は `file_path`/`old_string`/`new_string` の代わりに `patch` ドキュメントを受け取れます(Codex 形式: `*** Begin Patch` … `*** End Patch`、`*** Add File`、`*** Update File` + `@@` hunk、`*** Delete File`、`*** Move to`)。同じ 1 つのツールであり、patch モードも同じ HITL / 並行安全 / plan-mode / PTC ゲートと同じ metadata を通ります。

3 段階。最初の 2 段階のいずれかで拒否された場合、ディスクは**一切変更されません**:

1. **パース**(`file_tools/patch_parser.py`) — ヘッダー、hunk、パス検証(相対パスのみ: 絶対パス、ドライブレター、`..` は拒否)、上限(1 MB patch、100 操作、1 ファイル 100 hunk、2 万追加行)。
2. **プリフライト**(`file_tools/patch_apply.py`) — すべてのパスを `resolve_tool_path`(外部 / self-path ゲート)で解決し、patch 全体をメモリ上で**シミュレーション**します: ファイルの存在、バイナリ拒否、移動先の衝突、各 hunk を同じ 11 段階のファジーマッチャーで照合。不一致時は最も近いセクションで "Did you mean?" を出します。
3. **コミット** — 操作ごとに `file_write_lock` + `atomic_write_bytes_no_follow`(作成は revision=`absent`)、`.py` は `_format_py_code`、`note_edit`、`sync_edited_file`、`claim_notice_for`、パスごとの evidence stale マーク。`ensure_checkpoint` は patch 全体で 1 回だけ。コミット失敗で停止し、完了済みは残り、残りは `skipped` — ロールバックなし。

str_replace モードは不変(`patch` が空なら従来の経路、フィールドも `_core` も同じ)。patch モードは読み取りライセンスを**要求しません** — str_replace と同じく二層 CAS が契約です。同じ patch 内で先に作成/削除したパスも対象にでき(add → update、delete → add)、move は hunk を伴えます。`tests/agent/tools/file_tools/test_patch_parser.py` と `test_patch_file_patch_mode.py` がパーサー、プリフライト拒否、コミット順、CAS、操作ごとのフック、「拒否時は書き込みなし」を固定します。

## 🧾 行セレクター、検索モード、書き込み時フォーマット

ファイルツールへの 3 つのモデル向け改良。すべて両エンジン/両経路でテスト済みです:

- **`read_file` の GJC 行セレクター**(`file_tools/line_selector.py`): `path:50-200` は範囲、`:50-200,960-973` は複数、`:42` は 1 行、`:conflicts` は git コンフリクト块、`:raw` は行番号なし全文。セレクターは offset/limit より優先されます。単一範囲は既存のページング機構に変換され(トークン予算・ストリーミングはそのまま、完結した単一範囲の読み取りは書き込みライセンスを維持)、複数範囲/コンフリクト表示は不連続(`...` で結合、`selected: true`)、最大ページの 2 倍を上限に EOF 越過はクランプ+ヒント、**書き込みライセンスは付与されません**。セレクターは最後のコロンのみ、しかも後継が文法に一致するときだけ — `C:\file.py` はパスのまま、`C:\file.py:50-200` は正しく分割 — スキーマのバイナリ検査はセレクターを先に剥がすので `archive.zip:10-20` も拒否されます。
- **`search_files` 出力モード**: `output_mode="count"` はファイルごとに 1 件の `{"path", "count"}`(ページはファイル単位)、`multiline=true` はパターンの跨行一致を許し(rg `-U`。walk は `newline=""` で読み、両エンジンが同じバイトを見て開始行を報告)、`type=<言語>` は言語名を両エンジンが同じように適用するファイル名 glob に変換します(21 言語。`file_glob` と `type` は併用可。未知の言語は候補一覧付きエラー)。count 集約は通常の `--json` match フレーム上で走り、両エンジンのパス表記も同じ方式なので答えが一致します。
- **`write_file` の書き込み時 LSP フォーマット**: 非 `.py` の上書きは**取得済み**の言語サーバーに `textDocument/formatting` を依頼し編集を適用します(コールドスタートはしません — 書き込みがサーバー起動のコストを払わないため)。サーバーなし/非対応メソッド/超大ファイル/転送失敗ではファイルは書いたまま、書き込みライセンスのリビジョンはパスの**後**に取られ、フォーマット後のバイトを指します。`.py` は autopep8 のまま。

## 🔒 Shadow git チェックポイント（旧 git 準備ゲートは廃止）

バインドされたプロジェクトは**もう**リポジトリに初期化されません。sherry はユーザーの `.git` で `git init` / `add` / `commit` / `reset` / `checkout` / worktree を実行しません。各ターンの最初の書き込みで `shadow_git.ensure_checkpoint()`（write_file、patch_file、terminal、python_repl）が `GIT_DIR`/`GIT_WORK_TREE`/`GIT_INDEX_FILE` を分離し、共有 bare store `APP_HOME/checkpoints/store`（プロジェクトごとに `refs/sherry/<hash>` ブランチ）にスナップショットします。失敗しても書き込みは続行します（fail-open）。

共有 store はプロジェクトごとに `refs/sherry/<hash>` の `commit-tree` チェーンを持ちます。store の `info/exclude` に秘密情報・大きなディレクトリの除外を `git add -A` の前に書き、各チェーンは**最新**の `SHADOW_GIT["max_snapshots"]`（100）個だけ保持します——チェーンはプロジェクトルート単位で全セッション（サブエージェント含む）が共有するため、枠が小さいと並行ファンアウトで直近 1〜2 ステップまで縮みました。100 は履歴部分のソフト上限です。各ターンの最初のスナップショットがそのターンの floor（置き換えたチェーンの先端）を記録し、剪枝は有効な floor を決して越えません（1 回のファンアウトや編集メッセージの巻き戻しが 1 ターンで 100 コミットを超えることがあります）。ターンが終わると超過分は解放されます。古い端は `git replace --graft` で切り落とすため、残るコミット（先端を含む）のハッシュは変わりません。メッセージ編集はワークスペースを編集したターンの floor まで巻き戻し、そのターンが作ったファイルを削除します。スナップショットのないターンには floor がなく、ファイルを触らずに編集だけが進みます。復元前に `pre-restore` スナップショットを取り（undo の undo）、単一ファイル/全体を復元できます。復元は内部専用です——エージェント向け `checkpoint` ツールとパネルのリセットルートは削除されました。git graph はこのチェーン（ブランチ表示 `checkpoint`）を読みます。

読み取りはゲートされず、非 git ディレクトリも正常な結果です。shadow store はグローバルで（プロジェクト内にないため clone にも付いてきません）、`SHADOW_GIT["enabled"]=False` で全フックが no-op になります。 `SHADOW_GIT["store_dir"]`（または `SHERRY_SHADOW_GIT_DIR`）で共有 store を別の場所へ向けられます。eval harness は run 単位のディレクトリを使うため、インスタンス同士でスナップショットを共有しません。`wait_for_idle()` と `freeze()` が teardown のバリアで、進行中のスナップショットを待ち、遅れて来る書き込みを止めてから revert します。

## 📖 読み取り先行ライセンス

`write_file` は盲目の上書きです：対象を読まないため、CAS へ持ち込める revision がなく、このセッションが一度も見ていない内容を破壊し得ました。`read_state.py` が欠けていた前提条件を供給します——プロセス内 LRU の `(セッション, 解決済みパス) → revision` 写像で、共有 `registry.db` の `read_licenses` テーブルに保存され、再起動後最初の `licensed()` 呼び出しで遅延復元されます。餌は次の 2 つの事象だけです：

- **完全**な `read_file`（先頭ページ、切り詰めなし。部分読みは何も許諾しません）。revision は開いたディスクリプタの `fstat` から取るため、読み取り中に差し替えられたパスが、セッションの見ていないバイトを許諾することはありません。
- セッション自身によるファイル全体の `write_file`。その内容はセッションが書いたものだからです。

セッション自身の `append` や `patch_file` は、すでに保持しているライセンスを**前進**させるだけであり、決して新設しません——差分はファイル全体の知識ではありません。ライセンスは `expected_revision` としてアトミック書き込みへ渡り、したがって：

- セッションが一度も読んでいない既存ファイルは、`read_file`/`patch_file` を促すヒント付きの「まず読む」エラーで即座に拒否されます；
- 読み取り後に変わったファイルは、同時書き込みを捕まえるのと同じ表明で拒否されます；
- まだ存在しないパスは `absent` として許諾され、他の書き手に先を越された作成は上書きではなく拒否されます；
- ディレクトリやシンボリックリンクの対象はゲートを素通りします——それ自身のエラーが正しい答えであり、「まず読む」は無意味だからです。

アクティブなレジストリには上限があり（4096 件、LRU）、**永続化されます**：ライセンスは `registry.db` に upsert され、再起動後に遅延復元されます。したがって未変更のファイルは直接上書きでき、プロセス停止中に外部で変わったファイルは引き続き CAS で拒否されます。すべての DB 操作は fail-open で、テーブルが読めなければ従来の「まず読む」へ退化し、編集を失うことはありません。追い出しはテーブル行も削除するため保護が復活せず、30 日間更新のない古い行は起動時に掃除されます。セッション削除はメモリと行の両方を消します。

**圧縮もライセンスを終わらせます。** 要約ミドルウェアが `read_file` の結果を捨てるとき——内容がパスだけを挙げる要約に置き換わります——その読み取りが与えたライセンスも同時に破棄され、以降の `write_file` は古い記憶からの盲目的な上書きではなく「まず読む」と答えます。失うのは**最新の**読み取りが捨てられたファイルだけです：保持側の末尾にあるより新しい読み取りはライセンスを保ちます。このスキャンは fail-open で、パス引数を解決できない場合や、読み取り後にセッションがプロジェクトディレクトリを切り替えた場合は従来の挙動（ライセンスが残る）へ劣化します。

## 🌱 隔離サブエージェントワークスペース（git worktree）

`sessions_spawn(isolation=True)` は子にプロジェクトの **git worktree** を与えます（実装は `agent/tools/subagent/isolation/`、ワークスペースは `src/data/isolated/` 配下、子の cwd は `<workspace>/tree`、ブランチは `sherry/<run8>`）。子はそこで端から端まで働き——自らのツール、`terminal`、テスト——実行が終端に達したとき、完了メッセージの配達の前に announce フローがツリーをマージします（静かな子の仕事も同様にマージされます）。

**一段だけ。** cwd がすでに隔離ワークスペースの中にある spawn は、そのツリーを再利用します：`isolation=True` はそこで無視され（info ログを 1 行）、拒否はされません。`max_spawn_depth` は 2 なので、その cwd は spawn を発行した ORCHESTRATOR のもので、そのツリー自体がすでにプロジェクトへマージされます——worktree の worktree はマージ・衝突面・CAS 検査を一段ずつ増やすだけで、隔離境界は増えません。判定は `isolated_workspaces_dir()` に対するパス検査（`_is_inside_isolated_worktree`、`spawn/core.py`）で、git コマンドは走らせないため git の可用性に依存しません。

ベースラインは**ダーティな作業ツリー**です：`git stash create` がユーザーの未コミット変更を、ツリーを切る revision に変えます（stash スタックはそのまま）。したがって子はユーザーが実際に持っている内容を見ます——最後のコミットではなく、そこへ静かに巻き戻ることも決してありません。チェックアウトはコミット済みの内容しか運ばないため、残りは実行が `SUBAGENT_ISOLATION` の二つの表に従って物化します（プロジェクトの `.worktreeinclude` が追記でき、パスの次の行に `# wti=symlink|copy`）：

- **シンボリックリンク**——共有されるマシン状態：`src/`、`workspace/memory`、`workspace/sessions`、`cron_jobs.json`、`skills/auto`、`client/node_modules`。全ツリーが一つの inode を共有し、それが SQLite の `-wal`/`-shm` の整合と、リンク越しに取ったロックが親の書き手を排除すること（正しい意味論）を成立させます；
- **コピー**——二つのツリーが共有してはならない可変状態：`.omo`（計画と進捗）；
- **未追跡ファイル**は個別にコピーされます：`git stash create` は決してそれらを運ばないため、この段がなければ子はユーザーが今作ったファイルを見られません；
- 物化されるのは git が実際に無視しているパスだけであり、キャッシュ（`node_modules`、`.git`、`.venv`、`__pycache__`、`dist`、`build` など）はコピーもマージもされません。

ベースラインはユーザーリポジトリのコミットではなく、プロジェクトの **shadow チェックポイント** です。拒否パターンは共有 store の `info/exclude` にあり、worktree は shadow store に登録され、`.git` や `.sherry-isolation-repo` マーカーは作りません。sherry は決して push せず、リモートを追加せず、ユーザーの履歴を書き換えません。

物化リンクを経由する読み取りは隔離の内側のままです：`resolve_external_path` はその実行のマニフェストが記録したパスだけを免除するので、ツリー内の `src/…` は HITL の「外部ファイル」承認を起こさず、ツリー外への任意のシンボリックリンクは依然として確認を求めます。

マージは他の場所と同一の規則を逆向きに適用するもので、親ルート単位の `flock` の下で行います：

- ワークスペースのマニフェスト（`snapshot.json`）は作成時点の通常ファイルごとの revision を記録し（メンバーはツリーから、revision は親から、mtime を揃えて未変更ファイルが変更と読まれないように）、ベースライン revision とブランチも記録します；
- 子が変更したファイルは、親がまだスナップショット revision を保つ間だけ適用されます——そうでなければ**衝突**で、親のファイルは手つかずのままです；
- 新規ファイルは空きにのみ作成されます；削除は親が依然一致することを要します；シンボリックリンクは決して貫通マージされません（スキップして報告）；
- マージされる各コードファイル（Python / TS / TSX / JS / JSX / Rust / Go）は書き込みの前に**シンボル単位**で比較されます——改名（同じ kind、同じ所属クラス、名前距離 ≤ `SUBAGENT_ISOLATION["interface_diff_rename_levenshtein"]`）、削除、追加は完了返信の **Interface changes** 節に載ります。別のサブエージェントのファイルがまだ**古い名前**を呼んでいる可能性があるためです。この比較は fail-open で（巨大なファイルや解析不能なファイルはその節に注記されるだけで、決して致命的にはなりません）、上限もあります（10 ファイル、種類ごとに 20 件）。


### シンボル面（そしてそれを迂回する shell）

テキスト CAS が守るのはバイトであり呼び出し側ではありません: `foo(a, b)` → `foo(a, b, *, timeout)` は衝突なくマージされ、すべての import を壊します。4 つの追加がその隙間を埋めます——いずれも書き込みを止めず、すべてフェイルオープンです：

- **呼び出し形状の変化を報告。** シンボルの `(kind, name, parent)` が残ったまま引数/戻り値の形状が変わると、`changed: foo(a, b) → foo(a, b, *, timeout=1)` として節に載ります（現状 Python のみ：正規化した引数テキスト＋戻り値注記の有無。空白は畳むため純粋な整形は変更になりません）。モジュールレベルの代入も `variable` シンボルとして面に入ります——モジュール定数の改名は関数改名と同様に importer を壊します。この面は**インターフェース比較専用**の opt-in で、コード索引（callers/explore）は従来どおり関数・メソッド・クラスのみを列挙します。
- **レポートが呼び出し元を名指し。** コード索引の `import_edges` が「誰がこの名前を import しているか」を**読み取り専用**・上限付きの逆引き（`agent/tools/code_intel/indexer.py::importers_of_names`）で答えます。索引が無ければ空——マージが索引構築を起こすことは決してありません。影響ファイルは `affected importers` に列挙され、同時に証跡台帳で stale になります。これにより、変更されたモジュールを一度も触っていない「純 import ユーザー」の緑の証跡が残りません。
- **任意のマージ時判定。** `EVIDENCE_REGRESSION_GATE["merge_reverify_enabled"]`（既定**オフ**）は、影響 importer をカバーする親セッションの passed コマンドを 1 回だけ再実行し（`merge_reverify_max_commands` = 5 で上限）、broken/unmark を追記します——「この改名で呼び出し元が壊れたか」がマージ時点で分かり、何ターンも先の finish ゲートを待ちません。安全仕様は finish ゲートと同じ（許可リスト、シェル無し、1 回）。ループ防止は構造的に成立します：再実行は台帳行を読みイベントを追記するだけで、追記されたイベントが再実行やマージを引き起こすことはありません。
- **shell の書き込みも記帳。** `terminal` / `python_repl` はファイルツールが見えない経路で書き（許可も CAS も無し）、従来は台帳行を一切残さず、そのセッションの `modified_files` は空のままでした。コマンド前の状態は shadow store にあるので、`git diff --name-only` が変更点を名指しし（内容比較なので `touch -d` では騙せません）、各パスは `write_file` と同じ `mark_evidence_stale` 経路を通ります。REPL の制限 builtins は `open` を止めますが、クラス内省で `os` に到達できます——比較は結果を見るのでどちらも捕捉します。

**再実行ゲートは書き換える formatter を実行しません。** `black`、`prettier`、`ruff format` は許可リストにあり、記録された `black foo.py`（`--check` 無し）は finish 時の再実行で許可/CAS スタック全体を迂回してファイルを書き換えていました。formatter は報告専用の形（`--check` / `--diff`、または `ruff check`）でのみ検証コマンドとして扱われ、裸の呼び出しは**スキップ**されます（失敗にはしない）ので、使えない記録がフローを止めることはありません。

きれいなマージは worktree を登録解除し、そのブランチを削除してワークスペースを消します。衝突のあるマージは `<workspace>/tree` を検査用に残し、マニフェストを消費します——同じツリーが二度マージされることは決してありません。親が読む完了返信には報告が添えられ（`applied`、`created`、`deleted`、インターフェース変更、そしてパスごとの全衝突）、マージされたパスは親の証跡台帳で古いものとして印されます。

## 🤝 エージェント間の協調（クレーム + 発見ボード）

上の層は**機械的**です：バイトレベルの喪失を止めますが、誰の意図も知りません。2 つの advisory かつ opt-in の面がその意図を補います——いずれも既定で**オフ**（`COORDINATION`、環境変数 `SHERRY_COORDINATION_CLAIMS` / `SHERRY_COORDINATION_FINDINGS`）、読み取り中心で、**書き込みを拒否することは決してありません**：

- **パスのクレーム**（`claim_scope`）——「これからこれらのパスを書く」。同じパスを書く仲間はツール結果に**1 行**の注意（`claim_notice`）を受け取り、書き込みは成功します。注意は (session, path) 単位で 10 分窓のうち 1 回（エージェント層は turn id を見られません——それはサーバーの turn scope にあります——が、窓が同じノイズ抑制を新たな結合なしで実現します）。クレームは `COORDINATION["claim_ttl_seconds"]`（1800 秒）で失効し、`release=true` でタスク終了時に解放、失効行は次のクレーム書き込み時に掃除されます。
- **仲間の発見**（`share_finding` / `peers_findings`）——兄弟エージェントが `FAIL`（試したが駄目）、`FACT`（確認済み）、`PATCH`（このファイルのインターフェースが変わった）を共有します。読み取り側は通常のクエリです（空白区切りの全語がテキストまたはファイルパスに一致、任意の kind フィルタ、上限あり）。ボードが有効ならマージも `PATCH` を自動公開するため、「誰が何を変え、インターフェースが動いたか」を親に聞かずに答えられます。

保存は**プロジェクトごとに 1 つ**の SQLite ファイル `<project>/.sherry/coordination.db`（`claims` + `findings`、`busy_timeout` 30 秒、WAL、現行スキーマのみ）。遅延作成で、**読み取りでは作成しません**：`.sherry/` が無いプロジェクトは空を返すため、クエリがユーザーのツリーを汚すことはありません。**ボードの内容は system prompt に決して入れません**——書き込みごとに変わるため、入れるとプロバイダのプレフィックスキャッシュが壊れます。ツール呼び出しだけで出入りします。

両スイッチがオフのとき、`build_main_tools()` はこの機能の無いビルドと**バイト単位で同一**で、`GET /agent/catalog` に coordination グループも出ません：既定のツール面、そのトークンコスト、すべてのプリセット payload が変わりません。

子エージェントもこのボードを使えます：統合された両モードは調整ツールを含む登録済みの完全な子ツール面を共有し、`claim_scope` を呼べるのは `executor` モードのみ、`share_finding` / `peers_findings` は両モードで利用可能です。ツールは `metadata["subagent_roles"]` を持ち、`SubagentToolRoleGate` が実行時にモードを強制するため、読み取り専用の `explore` 子は書き込み意思を表明できません。ボードが有効なときだけ子のツール面に現れ、両スイッチがオフなら子が見るものは以前とまったく同じです。

## 🔒 サブエージェントの書き込み範囲（`writable_dirs`）

`sessions_spawn(writable_dirs=[...])` は子エージェントの実行レコードにディレクトリの許可リストを固定します。すべての書き込み経路——`write_file`、`patch_file`（単一ファイルと複数ファイル patch）、そして `terminal`（`> `、`cp`、`mv`、`tee`）——は `session_id` で呼び出し元を解決し、ファイルシステムに触れる**前**にリスト外のターゲットを拒否して、親に範囲の緩和を求めるよう `ToolException` でエージェントに伝えます。読み取りは制限されず、OS サンドボックスが有効なときは依然として真の障壁です。これは `sandbox=False` でも機能するアプリケーション層の補完です。`writable_dirs` を省略すると、メインセッションの spawn はプロジェクトルートを既定値とし、子孫は requester の固定スコープを継承します（`b740c56a`）。継承した範囲は狭めることのみ可能で、広げることはできません。

子孫は同じ集合またはその部分集合しか要求できず（`validate_writable_dirs`）、冗長な入れ子エントリは拒否されます。第一層が `project_root` 外のディレクトリを要求する場合は HITL を経由し（オペレータのいないターンは fail-closed）、範囲はモデルが偽装できるツール引数ではなく `session_id` で実行レコードから検索されます。失敗または強制終了した子エージェントも handoff を生成します。`build_fallback_handoff` が `writable_dirs` 制約を `failed_branches` に記録し、`build_continuation_task` が直前の子の `success_steps` / `failed_branches` を後継に渡すため、再探索しません。TaskFlow ステップはディスパッチ時に `allowed_paths` をこの範囲へマッピングします。

## ⚖️ 代替案と実測

**行ハッシュ編集（omo の hashline）**は実装していません：ファイル全体の CAS より細かく——編集が触れた行だけを比較します——read ツール自身の出力形式の変更を要しますが、上の 4 層が対象の静かな消失故障をすでに消しています。

**rename 後のディレクトリ `fsync`** は有効化していません。本機（f2fs）での実測：書き込み 1 回はディレクトリ `fsync` 付きで 1.34 ms、なしで 0.52 ms——書き込み経路の 2.6 倍、絶対値で 1 ファイルあたり約 0.8 ms。買えるものは狭い：ファイルのデータはすでに `fsync` 済みなので、電源断が破れたファイルを残すことはなく——起き得るのは編集が以前の内容へ静かに戻ることだけで、これは主流のエディタも同じです。プロセスクラッシュには何も要りません：ページキャッシュが残ります。どこかの配備が「確認された書き込みは電源断を生き延びる」と約束するなら、フラグの後ろの 1 行です。

## 📏 巨大ファイル

`read_file` は以前、500 行を切り出す前にファイル全体を読み込み（デコードし、
行に分割し）していました。200 MB のログが丸ごとヒープに載り、トークン上限は
**応答が完成した後**にしか効きませんでした。現在は呼び出し順に三つの関門が
あります:

- **schema 関門** — `file_path` バリデータが `open`/`stat` の前にバイナリ拡張子
  （`.zip` / `.exe` / `.db` / …）とブロックするデバイスパス（`/dev/zero` …）を
  拒否します。拒否文はモデルに届きます（フィールド単位のエラーなので、agent の
  tool node が空の「修正してください」に置き換えません）。
- **全体読み込みの拒否** — `TOOLS_TIMEOUTS["read_file_max_whole_read_bytes"]`
  （256 KiB）以上で、呼び出し側が範囲を指定していない（`offset=1` + 既定
  limit）場合、サイズと offset/limit のヒントを返して拒否します。同じファイルの
  範囲読み込みは決して拒否されません。
- **ストリーミング** — `read_file_fast_path_threshold_bytes`（10 MiB）以上では
  `read_file_stream_chunk_bytes`（64 KiB）単位で走査し、増分デコーダでチャンク
  境界をまたぐマルチバイト文字を処理、改行をすべて数えて正確な `total_lines` を
  得て、要求されたウィンドウ（＋切り詰めた行の先頭）だけを保持します。ピーク
  メモリは O(チャンク + ウィンドウ) で、O(ファイルサイズ) ではありません。
  ページは同じ `_window` のトークン予算を通り、結果は `oversized: true` /
  `truncated: true` を持ち、**書き込みライセンスを発行しません**（ページ表示は
  全体を読んだ証明ではない）。`truncated_by_token_cap` はトークン予算切れか
  行ウィンドウ/EOF かを示します。

## 🗂️ リソースファイルとエンコーディング

ツールが編集するのは**テキスト**であり、ライセンスがそれを構造的な前提にしました：
以前は PNG を読むと置換文字の画面がモデルに渡り、さらには上書きライセンスまで付与
されたため、画像が文字化けで置き換わり得ました。いまは
`file_utils.sniff_text_encoding` が、まず BOM、次に NUL バイト / UTF-8 デコードで判定します：

- **UTF-8、BOM 付き UTF-8、UTF-16（LE/BE）** は通常どおり読み書きでき、ライセンスが
  コーデックを引き継ぎます——`write_file` と `patch_file` はファイル**自身の**エンコーディングで
  書き戻すため、UTF-16 の設定は BOM とバイト順を保ち、ビッグエンディアンのファイルは
  ビッグエンディアンのままです。
- **それ以外はリソースファイル**です：`read_file` はサイズと `terminal` のヒントだけを返して
  **ライセンスを一切与えず**、`patch_file` は拒否し、`write_file` はライセンスを参照する前に
  拒否します。これが画像やアーカイブをテキストで置き換えさせない仕組みです：バイナリは
  ライセンスを決して持たず、したがって何もテキストで書けません。
- **BOM のない旧来のコーデック（GBK/GB18030）は推測せず拒否**します——誤った推測で
  別コーデックに書き換えるのは、対処可能な拒否より悪いからです。逃げ道は `terminal`（cp / python）。
- **`append` は UTF-8 のみ**：UTF-16 ファイルへの追記は UTF-8 バイトを書き込むか、ファイル
  途中に 2 つ目の BOM を差し込むことになるため、「読み取って全体を書き直す」を返します。
- 隔離ワークスペースのマージは終始バイト単位なので、テキストツールが編集しないリソース
  ファイルも正確にマージされます。

## 🌐 Web ファイルブラウザ (`GET /project/file*`)

読み取り専用ブラウザはセッションのプロジェクトディレクトリ内でパスを解決し、ツールと同じ `O_NOFOLLOW` プリミティブで開きますが、これは人間向けの画面であり、エージェントの外部パス HITL フローは通りません。2つの拒否が資格情報経路を塞ぎます(2026-11-09 監査 H1): **プロジェクト未バインド**のセッションはファイルを読めません(フォールバックルートが sherry のチェックアウトそのもので、`path=.env` が全モデル API キーを返していました)。チェックアウトをバインドしていても、エージェントツールと同じ `_ROOT_SENSITIVE_FILES` リストで sherry 自身のルート設定/資格情報ファイルを拒否します。ツリー端点は API 対等性のため名前を返し続け、バインドした**ユーザープロジェクト**自身の `.env` はユーザーのファイルとして閲覧できます。テスト: `tests/server/test_project_files.py` が境界と上記の拒否を固定します。

## 🚧 境界

- プロセス間ロックは勧告的です：外部エディタは取りません。そこでの答えは CAS の各層です。
- `terminal`、`python_repl`、ast-grep の書き換えはロックもライセンスも完全に迂回します（サブプロセス）。シェルコマンドでファイルを書く Agent は、ここの保証の外側です。
- ネットワークファイルシステム：`flock` の意味論は NFS で信頼できません。ローカルディスクが対象です。
- ハードリンクは設計上切れます：`os.replace` は inode を交換するため、古い内容へのハードリンクは古い内容を保ちます。

## 🧪 テスト

セレクター/検索/フォーマットのカバレッジ: `test_line_selector.py`(パーサー+ツール統合、Windows ドライブレター、ライセンス)、`test_search_modes.py`(両エンジンの count/multiline/type)、`test_lsp_write_format.py`(フェイルオープン行列+ライセンス順序)、`test_terminal_timeout_behavior.py` と `test_terminal_persistent_cwd.py`(タイムアウト収容+cwd/env 永続化)。

patch モード: `test_patch_parser.py`(ヘッダー、hunk、パス/上限の拒否)と `test_patch_file_patch_mode.py`(add/update/delete/move、複数 hunk、拒否時に無変更、部分コミット停止、UTF-16、フック)。

書き込み範囲: `tests/agent/tools/subagent/test_writable_dirs.py` が部分集合/冗長の准入ゲート、`check_writable_dir` と terminal の `cp`/`mv`/リダイレクト/tee の傍受、プロンプト指令、フォールバック handoff / 継続契約を固定します。

`tests/agent/tools/file_tools/` が書き込み経路を固定します：`test_atomic_write.py`（原子性、シンボリックリンク拒否、二層 CAS、残留掃除）、`test_file_write_concurrency.py`（並行パッチ、破れ読みの不在）、`test_file_lock_cross_process.py`（実プロセス 2 つ、`kill -9` での解放）、`test_read_before_write.py`（ライセンスのマトリクス、再起動後の永続化を含む）、`tests/agent/tools/pub_base/test_read_state.py`（SQLite upsert、遅延復元、追い出し、消去、古い行の走査）、`tests/agent/middlewares/test_license_invalidation.py`（圧縮が捨てた読み取りのライセンスを破棄すること）。`tests/agent/tools/subagent/test_workspace_isolation.py` はダーティなベースライン、auto-init の拒否リスト、物化（リンク・コピー・未追跡ファイル）、外部パス免除、マージ CAS、衝突、シンボリックリンクのスキップ、インターフェース変更の報告、親ルート単位の直列化を固定します；`tests/agent/tools/code_intel/test_symbol_diff.py` はシンボル比較器（改名の対応付け、グループ規則、作成/削除、エラー経路）を固定します。

## 🗺️ ファイルマップ

| パス | 役割 |
| --- | --- |
| `agent/tools/pub_base/atomic_write.py` | アトミック書き込み、revision 識別子、残留掃除 |
| `agent/tools/file_tools/patch_parser.py` | マルチファイル patch パーサー: パス、hunk、上限 |
| `agent/tools/file_tools/line_selector.py` | GJC 行セレクターパーサー: 範囲/コンフリクト/raw、Windows 対応 |
| `agent/tools/file_tools/patch_apply.py` | プリフライト模擬 + 操作ごとのコミット(CAS、ロック、フック) |
| `agent/tools/pub_base/path_lock.py` | プロセス内パス単位ロックのレジストリ |
| `agent/tools/pub_base/file_lock.py` | `flock` sidecar、`file_write_lock`、`FileBusyError` |
| `agent/tools/pub_base/read_state.py` | 読み取り先行ライセンスのレジストリ、`registry.db` に永続化 |
| `agent/tools/pub_base/shadow_git.py` | 共有 shadow store + プロジェクト別 ref、自動スナップショット、復元、履歴読み取り |
| `agent/tools/pub_base/path_utils.py` | `writable_dirs` 範囲検索（`session_writable_dirs`）と書き込み前 `check_writable_dir` |
| `agent/tools/subagent/spawn/validation.py` | `validate_writable_dirs` 部分集合/冗長の准入ゲート |
| `agent/tools/subagent/spawn/handoff.py` | 失敗実行のフォールバック handoff + `build_continuation_task` |
| `agent/tools/subagent/isolation/worktree.py` | ダーティなベースライン、auto-init と拒否リスト、worktree ライフサイクル |
| `agent/tools/subagent/isolation/materialize.py` | 無視・未追跡パスの物化 |
| `agent/tools/subagent/isolation/tree.py` | ワークスペースの worktree、マニフェスト、破棄 |
| `agent/tools/subagent/isolation/merge.py` | ロック付き・CAS 検証済みのマージバック |
| `agent/tools/subagent/announce/workspace_merge.py` | マージフック + 完了返信内の報告 |
| `agent/tools/code_intel/symbol_diff.py` | あるファイルの 2 リビジョン間のシンボル単位の差分 |
