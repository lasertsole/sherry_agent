# 🧱 分離機能と優先順位

[English](README.md) · [中文](README.zh.md) · [한국어](README.ko.md) · **日本語**

> [Tool Sandbox](../README.ja.md) の一部：分離機能（L1 環境変数スクラビング、L2 OS ネイティブバックエンド、コマンドと機密ファイルのゲート、HITL バイパス承認、ファイルツールのパスゲート）と権威ある優先順位マトリクス。

---

## 🧱 分離機能

### 1. 環境変数洗浄(`scrub_env`)、L1、無条件

`scrub_env(base_env=None)` はすべての子プロセスに渡す安全な環境ディクショナリを作ります。純粋関数で(`os` / `re` のみ、IO なし、ログなし)、入力を決して変更せず、値は検査せず変数**名**だけを見ます。両ツールの同期・非同期の生成地点すべてで実行され、承認済みの `sandbox=False` 呼び出しでも実行されます。

| ルール区分 | マッチ規則 | 結果 | 例 |
| :--------- | :--------- | :--- | :--- |
| **完全一致名で保持** | 大小文字を無視した完全一致 | 保持、すべての拒否規則より優先 | `PATH`、`HOME`、`USER`、`USERNAME`、`LANG`、`TERM`、`TMPDIR`、`TMP`、`TEMP`、`SHELL`、`LOGNAME`、`PYTHONPATH`、`PYTHONUTF8`、`VIRTUAL_ENV`、`COMPUTERNAME`、`SYSTEMROOT`、`SYSTEMDRIVE`、`WINDIR`、`COMSPEC`、`PATHEXT`、`OS`、`PROCESSOR_ARCHITECTURE`、`NUMBER_OF_PROCESSORS`、`APPDATA`、`LOCALAPPDATA`、`USERPROFILE`、`HOMEDRIVE`、`HOMEPATH` |
| **接頭辞で保持** | 名前が `LC_`、`XDG_`、`CONDA` で始まる | 保持、すべての拒否規則より優先 | `LC_ALL`、`XDG_CONFIG_HOME`、`CONDA_TOKEN` |
| **強制拒否(プロジェクトのシークレット)** | 大小文字を無視した完全一致 | 常に除去 | `MAIN_LLM_API_KEY`、`AUXILIARY_LLM_API_KEY`、`TAVILY_API_KEY`、`LANGSMITH_API_KEY`、`ITTT_API_KEY`、`VTTT_API_KEY`、`TTI_API_KEY`、`RERANKER_API_KEY`、`EMBEDDING_API_KEY`、`STT_API_KEY` |
| **部分文字列ブロック** | 名前が `KEY`、`TOKEN`、`SECRET`、`PASSWORD`、`CREDENTIAL`、`PASSWD`、`AUTH`、`DSN`、`WEBHOOK`、`BEARER`、`APIKEY` のいずれかを含む(大小文字を無視) | 除去 | `MY_CUSTOM_TOKEN`、`AWS_SECRET_ACCESS_KEY` |
| **そのまま通過** | どの規則にも該当しない | 変更せず保持 | `EDITOR`、`GIT_AUTHOR_NAME` |

- **優先順位**: 保持(完全 / 接頭辞) > 強制拒否 > 部分文字列ブロック。`CONDA_TOKEN` は `TOKEN` を含みますが接頭辞保持で生き残り、`PATH` を*含むだけ*の名前(例: `KEY_PATH_DELIM`)は保持名ではないため `KEY` の部分文字列規則で除去されます。
- これは**ホワイトリストではありません**: どの規則にも当てはまらない変数はそのまま通ります(ホワイトリスト専用モードは `PATH` を失わせて子プロセスを壊します)。
- 除去された変数名はログに書かれないため、シークレット名がログに漏れることはありません。

### 2. OS ネイティブサンドボックスバックエンド (L2)

**Linux: bubblewrap(`bwrap`)**。コマンドは順序が耐荷重構造である list-exec 形式の argv で包まれます:

```text
bwrap
  --ro-bind / /                              # ルートファイルシステム全体: 読み取り専用
  --bind <プロジェクトルート> <プロジェクトルート>   # 唯一の書き込み可能な場所:
  --bind <一時ディレクトリ> <一時ディレクトリ>       # プロジェクトルート + 一時ディレクトリ(同一なら重複除去)
  --ro-bind /var/empty <機密ディレクトリ>      # リードシールド: 機密ディレクトリを空ディレクトリでマスク
  --ro-bind /dev/null <機密ファイル>           # リードシールド: 機密ファイルをマスク
                                             # (/var/empty が無い場合は --tmpfs <パス>)
  --tmpfs /tmp  --dev /dev  --proc /proc
  --unshare-all                              # 全名前空間を非共有化
  --die-with-parent  --new-session
  --clearenv                                 # 環境を空にする、すべての --setenv より前
  --setenv <K> <V> ...                       # 洗浄済みの変数だけ再注入
  -- /bin/sh -c "<コマンド>"                  # 包まれたコマンド
```

`--clearenv` がすべての `--setenv` より先に来ることと組み合わせて、洗浄済みディクショナリが本当の環境変数ホワイトリストになります。ルートファイルシステムは読み取り専用で、書き込みはプロジェクトルートと一時ディレクトリにしか落ちません。

**リードシールド。** `--ro-bind / /` は読み取りを「どこでも可能」にするだけで、無害にはしません。マスクがなければモデルは `cat ~/.ssh/id_rsa` を実行できます。そこで Linux と macOS のバックエンドは既定の機密パスリスト `DEFAULT_DENY_READ_PATHS` — `~/.ssh`、`~/.aws`、`~/.gnupg`、`~/.config/gh`、`~/.docker` — をマスクし、呼び出しごとに `_sensitive_read_paths()` が解決し、環境変数 `SHERRY_DENY_READ_PATHS`(`os.pathsep` 区切り、`~` 展開、空項目はスキップ、順序は保持、重複は除去)で拡張できます。bwrap のシールドは存在する各ディレクトリの上に空ディレクトリをマウントし(機密ファイルには `--ro-bind /dev/null`)、存在しないパスはスキップします(読むものが無く、bwrap は読み取り専用ルートバインドの下にマウントポイントを作れません)。`/var/empty` が無いホストではディレクトリは `--tmpfs <パス>` にフォールバックします。シールドは書き込み可能バインドの**後**に置かれ、書き込み可能なプロジェクトルートがマスク済みパスを再露出させることはありません。

**macOS: Seatbelt(`sandbox-exec`)**。コマンドは `sandbox-exec -p <profile> -- <cmd...>` として実行され、profile は次のとおりです:

```text
(version 1)
(allow default)
(deny file-write*)
(deny file-read* (subpath "<機密パス>"))            # 機密パスごとに1行、~ 展開
(deny file-read* (regex #"(^|/)\.env$"))           # 任意の深さの .env / .env.*
(deny file-read* (regex #"(^|/)\.env\."))
(allow file-write* (subpath "<プロジェクトルート>"))
(allow file-write* (subpath "<一時ディレクトリ>"))
(allow file-write* (literal "/dev/null"))
(allow file-write* (literal "/dev/tty"))
```

順序こそが仕様です: `(allow default)` の下の `(deny file-write*)` は「ファイル書き込み以外はすべて許可」を意味し、その後の明示的 allow が2つの書き込み可能パスと `/dev/null`、`/dev/tty` のリテラルを再び開きます。リードシールドの `deny file-read*` ルールは `(deny file-write*)` の直後に置かれます: 機密パスごとに1つの `subpath` ルール(既定リストと `SHERRY_DENY_READ_PATHS` 拡張は bwrap と共通)と、任意の場所の `.env` / `.env.*` を覆う2つの正規表現ルールです。存在しないパスも拒否されます — 存在しないパスへの拒否は無害です。パスは `json.dumps` で埋め込まれ、パス中の引用符やバックスラッシュが sbpl 注入コードとして脱出することはできません。

**Windows: AppContainer + 制限トークン + Job Object(`WinSandboxBackend`)**。Windows には `bwrap` も `sandbox-exec` もなく、`wrap()` はプロセス作成属性を変えられません。そこでバックエンドは小さな launcher(`python -c` で zlib 圧縮・base64 のソースを実行)を返し、カーネルレベルの処理をそこで行います:

1. **AppContainer** —— ユーザーごとの profile(`CreateAppContainerProfile`、既存なら `DeriveAppContainerSidFromAppContainerName`)がパッケージ SID を与えます。launcher はその SID に `writable_roots` の継承可能な読み書き/実行/削除 ACE を付与し、コマンド自身の実行ファイル、venv のベースインタープリタ(`pyvenv.cfg` の `home`、`Lib`/`DLLs`/`python*.dll`)、launcher 自身のインタープリタに読み取り+実行を付与します。`UpdateProcThreadAttribute(PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES)` + `EXTENDED_STARTUPINFO_PRESENT` でプロセスを**コンテナ内**に作成します: 書き込みは許可ルートのみ、読み取りはパッケージ SID が許された範囲のみ。設定がネットワーク遮断を要求した場合は `internetClient` 能力を付けず、外向き socket は connect 時に拒否されます。システムツリー(`%SystemRoot%`、`%ProgramFiles%`)は既に `ALL APPLICATION PACKAGES` の読み取り+実行を持つためスキップします。バックエンドの `wrap()`(親プロセス側)が、**すべての経路**(AppContainer の有無を問わず)`%TEMP%`/`%TMP%` を許可された書き込み可能なルートへ向け直します。これにより書き込み面を広げずに一時領域を必要とするツールが動作します。launcher ソース自体はこれらの変数を書き換えません。
2. **制限トークン** —— 呼び出し元自身のトークンに `OpenProcessToken` + `CreateRestrictedToken(DISABLE_MAX_PRIVILEGE)`。子は全特権を失います(他プロセスのデバッグ、ドライバのロード、所有権の奪取が不可)。管理者権限は不要です。`DISABLE_MAX_PRIVILEGE` は `SeChangeNotifyPrivilege` を残すため、祖先ディレクトリごとに ACE を付けなくても許可済みパスを通過できます。
3. **Job Object** —— `ActiveProcessLimit`(`SHERRY_WIN_SANDBOX_MAX_PROCESSES`、既定 50)、`JobMemoryLimit`(`SHERRY_WIN_SANDBOX_MAX_MEMORY_MB`、既定 4096)、`KILL_ON_JOB_CLOSE`。fork bomb や OOM を封じ込め、launcher を殺す(ツールのタイムアウト経路)とコマンドと全子孫が死にます。子は**中断状態**で作成して job に割り当ててから再開するため、割り当ての隙間で逃亡プロセスを spawn できません。
4. **stdout/stderr 伝播** —— ツールは子の stdout を FILE ハンドルに向け、launcher は継承可能な複製を渡します(`STARTUPINFO.hStdOutput/hStdError` + `STARTF_USESTDHANDLES` + `bInheritHandles`)。これが無いとサンドボックス出力はどこにも届きません。

各層は独立に fail-open します——AppContainer profile/作成失敗は制限トークン経路へ、`CreateProcessAsUserW` は `CreateProcessW` へ、トークン失敗なら特権はそのまま、job 失敗ならトークンのみ——失敗は必ず Win32 エラーコード付きで stderr に出るので、ある層を禁じるホストポリシーは実行拒否ではなく明示的な降格になります。`SHERRY_WIN_SANDBOX_APPCONTAINER=0` で AppContainer 層を無効化できます(サンドボックス shell は Git Bash に戻る)。Windows の意図的な制限が 2 つあります: **MSYS2/Git Bash は AppContainer 内で初期化できない**(ランタイムがグローバル名前付きオブジェクトを必要とする)ため、サンドボックス shell は `cmd.exe` です。また DACL 付与と profile は永続するため、コマンド終了後も許可ルートに `S-1-15-2-…` ACE と AppContainer profile が残ります。
**プローブ(可用性確認)**。すべてのバックエンドが `probe() -> bool` を実装して結果をキャッシュしますが、**キャッシュのスコープは異なります**。`BwrapBackend` と `SeatbeltBackend` は**クラスレベルキャッシュ**(プロセスにつき1回プローブ、失敗結果もキャッシュ)を使用します。`WinSandboxBackend` は**インスタンスレベルキャッシュ**(`self._probe_cache`)を使用し、その遅延ファクトリは `get_backend()` の呼び出しごとに新しいインスタンスを生成するため、Windows ではプローブはプロセス1回ではなくディスパッチごとに再実行されます:

- `BwrapBackend.probe()`: `bwrap --ro-bind / / --proc /proc --dev /dev true` を3秒のタイムアウトでスモーク実行。バイナリの存在だけでは不十分です。Ubuntu 24.04+ の AppArmor 非特権 user namespace 制限は uid-map 段階ですべての bwrap を殺せます。だからこそ実際のスモーク実行だけが誠実な確認です。
- `SeatbeltBackend.probe()`: `shutil.which("sandbox-exec")` のみ。sbpl には終了コードベースのスモークプローブがありません。
- `WinSandboxBackend.probe()`: `OpenProcessToken` + `CreateRestrictedToken` + `CreateJobObject` がこのホストで成功すること。どれか失敗すれば、`bwrap` バイナリが無い場合とまったく同じく `auto` は降格し(`required` は拒否する)。AppContainer はプローブに含まれません: profile を拒否するホストでも制限付きトークン + Job Object(この節の番号では 2 と 3)は得られるため、拒否ではなく降格です。

**PTC はこのバックエンドを再利用します。** `execute_code`(プログラム的ツール呼び出し)は `sandbox` フラグを持たないため、どのポリシーでも `sandbox=True` 呼び出しと同様に振る舞います: 使えるバックエンドは `[sys.executable, script_path]` を包み、`SANDBOX_POLICY=required` でバックエンドが無い場合は spawn せずに `status: "sandbox_unavailable"` エンベロープを返し、`SANDBOX_POLICY=auto` でバックエンドが無い場合も spawn せず `status: "sandbox_unavailable"` を返します(PTC には HITL 経路がないため降格しません)。`off` のときだけサンドボックスなしで実行します。PTC は `allow_network=True` を渡すため、bwrap は `--unshare-all` の隣に `--share-net` を追加します：子は親の loopback RPC リスナーに到達する必要があり、書き込み/読み取りのサンドボックスは変わりません。Windows では同じフラグが `SHERRY_WIN_SANDBOX_BLOCK_NETWORK` も抑制します: launcher が AppContainer に `internetClient` 能力を付与して子をリスナーに到達させますが、ファイル/読み取りの閉じ込めは変わりません。したがって `SHERRY_WIN_SANDBOX_BLOCK_NETWORK=1` でも Windows の PTC 子プロセスは外向きネットワークを保持します——これは意図した設計上のトレードオフであり、ファイアウォール回避ではありません。[PTC ページ](../../ptc/README.ja.md)を参照してください。

**保護サブパスとネットワークポリシー。** 書き込み可能バインドの後に、`read_only_subpaths` は後続の `--ro-bind` で読み取り専用に再マウントされます（`.git/hooks`、`.git/config`、`.sherry`；`SANDBOX_PROTECTED_SUBPATHS` で追加可）。Seatbelt は書き込み許可ルールの後に `(deny file-write* (subpath ...))` を追加します。`SANDBOX_NETWORK=allow` は bwrap に `--share-net` を追加し、`deny` は bwrap のプライベートネットワーク名前空間を維持、Seatbelt に `(deny network*)` を追加、Windows に `block_network=true` を強制します。`inherit` は各バックエンドの既定を維持します（bwrap はネットワーク遮断、Seatbelt/Landlock は許可、Windows は `SHERRY_WIN_SANDBOX_BLOCK_NETWORK` に従う）。Landlock にはネットワークフックがなく読み取り専用サブパスも差し引けないため、一度だけ警告を出し `supports_read_only_subpaths = False` を宣告します。Windows バックエンドも現在 `read_only_subpaths` を強制しません（一度だけ警告、能力フラグ False）。

### 3. Command interception gate (all execution paths)

`SafeShellTool._run/_arun` は spawn 前に統一エンジン（`agent/security/command_interception/`）を呼び、メイン HITL の `ApprovalPipeline.check_command` が同じ結果を消費し、サブエージェント / PTC / LDW は terminal ツール経由で継承します。

- **パーサー**：クォート外の `&&` / `||` / `;` / `|` / 改行で POSIX 分割；`sudo` / `env` / `nohup` / `command` / `exec` / `time` のラッパー除去（深さ ≤ 8）；`sh|bash|zsh|dash|fish -c` と `cmd /c` の再帰（深さ ≤ 3、変種 ≤ 32）；リダイレクトトークンを保持。Windows は限定対応：cmd シェルでの `&` 分割、`powershell -Command` のリテラル再帰、`-EncodedCommand` を疑わしいと判定。`$()` / バッククォート / `eval` / ヒアドキュメント / ANSI-C クォート / `base64 -d | sh` は疑わしい構文として印付けし、完全解析はしません。
- **Hardline**（全スコープ・全アクセスモード、上書き不可）：絶対/ルート対象または `--no-preserve-root` への force `rm`、`mkfs`、任意の引数順の `dd of=/dev/*`、`shutdown` / `reboot` / `halt` / `poweroff`、フォークボム、絶対ルートへの `chmod` / `chown`、ブロックデバイスへのリダイレクト、`sysctl -w`、`iptables -F` → ツール層で `ToolException("Blocked: unsafe command.")`、メイン経路の HITL は拒否。
- **Critical**（メインは `PROMPT`、非メインは `FORBIDDEN`、`sandbox_operator` 継承時は例外）：再帰強制 `rm`、破壊的 git コマンド、シェルへのリモートパイプ、破壊的 SQL、publish、クラウドメタデータ/loopback 書込 SSRF、Windows の強制削除/URL 実行など。従来の 47 危険パターンはメイン経路で引き続きプロンプト（`pip install`、`rm -r` など）；未該当コマンドはサンドボックス優先 `ALLOW`。ローカルコマンドのクォート内文字（`git commit -m "explain rm -rf /"`）は hardline と誤判定しなくなりました。
- **疑わしい構文**：メインは `PROMPT_USER`（SMART は自動承認不可）、非メインは `FORBIDDEN`；YOLO / 継承 `sandbox_operator` は hardline 以外を許可します。任意のユーザー級 JSON 規則（`SRC_DIR/data/command_rules.json`、`SHERRY_COMMAND_RULES_PATH`）はメインの通常プロンプトを強めたり解除したりできますが、hardline/critical/疑わしい構文は解除不可、`bypass_sandbox` は常に False です。
- **既存 terminal チェックの互換**：`_check_dangerous` / `_check_hitl_danger` はエンジンの互換ラッパー（git 破壊的コマンドは従来どおり `_HITL_DANGER_MESSAGE`、hardline/再帰 rm 等は `Blocked: unsafe command.`）で、`DANGEROUS_COMMAND_REGEX` もテスト/patch 互換のためエクスポートされます。

**Project-rg 注入と grep ゲート。** 明示的なプロジェクト結合セッション（`project_dir_source(session_id) == "session"`）では `_inject_project_rg()` がセッション別 shim ディレクトリ `SESSIONS_DIR/<sid>/bin` を `PATH` 先頭に追加し、`rg` として ripgrep バイナリを公開します。grep ゲートはミドルウェア層（`SubagentGrepNudge`、メインとサブエージェントの両チェーン）にあり、`resolve_rg()` がバイナリを見つける間は、`grep` / `egrep` / `fgrep` を呼ぶ terminal コマンド（複合コマンド、パイプ、サブシェル、`xargs`、`find -exec`、shell `-c` を含む）を実行前に拒否し rg 案内エラーを返します。`rg` と `git grep` はブロックされず、ripgrep が無い場合や terminal の結果が rg 欠落を報告した場合はパススルーに降格し grep がフォールバックとして使えます。

**機密ファイルゲート（`_SENSITIVE_FILE_PATTERNS`、terminal のみ）。** `_run` と `_arun` の両方で `_check_sensitive_file_access(cmd_str)` は `_check_command_policy` の**後**、spawn の**前**に実行され、6 つのコンパイル済み正規表現のいずれかが結合コマンド文字列に一致すると `ToolException("Blocked: sensitive file access. …")`（`_SENSITIVE_FILE_MESSAGE`）を送出し、子プロセスは作られず、モデルを外部パス承認を通る `read_file` に誘導します：

| パターン | 対象 |
| :------ | :------ |
| `(cat\|head\|tail\|less\|more) … /etc/(passwd\|shadow\|sudoers)` | システム資格情報ファイル |
| `(cat\|head\|tail) … .env` | `.env` / `.env.*` の読み取り |
| `cp … .ssh/` | SSH 秘密鍵の持ち出し |
| `curl … -d @… .env` | dotenv のアップロードによる漏洩 |
| `(cat\|head\|tail) … ~/.ssh/`, `(cat\|head\|tail) … ~/.aws/` | ホームの資格情報 |

**これは緩和層であり障壁ではありません。** `dd`、`sed`、`python -c "open(…)"`、`$(< file)`、シェル変数、glob、ヒアドキュメントはリテラル正規表現を回避します。実際の読み取り境界は上記 L2 リードシールド（[§2](#2-os-ネイティブサンドボックスバックエンド-l2)）で、承認済み `sandbox=False` 呼び出しは意図的にサンドボックス外です。正規表現は明白な試行を止めて承認フローへ誘導するためのものです。

### 4. 人間が承認するバイパス経路

サーバー側の `sandbox=False` 呼び出しは意図的なバイパス要求です。モデルは送信できません(`terminal` / `python_repl` のスキーマに `sandbox` フィールドがない——2026-11-09 監査 H2)ため、この経路は内部/診断呼び出し元のためのものです。`HumanInTheLoop` ミドルウェアが動作していて YOLO でない**メインセッション**のグラフでは、`after_model` がその呼び出しを LangGraph の `interrupt()` の上に停めます:

- インタラプトのペイロードは完全なツール呼び出し(ツール名、引数、コマンドまたは query)を示し、`allowed_decisions: ["approve", "reject"]` を含みます。
- **承認**(`{"decisions": [{"type": "approve"}]}`): 元の引数のままで実行されます。環境は依然として洗浄され、cwd はプロジェクトルートに固定され、コマンドインターセプトエンジンも依然として適用されます。承認されたバイパスはスマート承認と危険コマンドの再確認を省きます。人間がこの呼び出し全体を承認したからで、ハードラインのブラックリストはその前にすでに走っています。
- **拒否**(または決定なし): 結果が内容 `User denied: <msg>. <BLOCKED_MESSAGE>` のエラー `ToolMessage` に置き換えられます。コマンドは決して実行されず、2つ目のインタラプトも発生しません。`GraphInterrupt` は飲み込まれずに再送出されます。
- **YOLO モード**(`is_yolo_mode`: `config.yolo_mode`、または `ApprovalMode.OFF`、または環境変数 `SHERRY_YOLO_MODE` が `1` / `true` / `yes`): インタラプトを省き、直接実行します(環境洗浄は依然適用)。
- **バックグラウンド / サブエージェントスコープ**: heartbeat と cron のツールには `caller_scope="background"` がスタンプされ、サブエージェントパイプラインは `caller_scope="subagent"` をスタンプします。それらのグラフには HITL ミドルウェアがないため、ツール層自体が `sandbox=False` を `ToolException` で強制拒否します。そこにインタラプトは存在せず、必要でもありません。

### 5. 外部ファイルパスゲート(ファイルツール)

上記の L1/L2 サンドボックスとは独立に、ファイルツール(`read_file`、`write_file`、`patch_file`、`search_files` など)はすべてのパスを `agent/tools/pub_base/path_utils.py::resolve_external_path()` で解決し、次の6段階のチェックを順に適用します:

1. **`ROOT_DIR` またはセッションのプロジェクトディレクトリの内側** — 安全なパスとしてそのまま返します。セッションがバインドしたプロジェクトディレクトリ（ツールが解決に使うルート）は「外部」ではありません。どの経路で問い合わせが来ても、そのディレクトリ自体と配下のファイルは承認を求めません。
2. **YOLO 拒否リスト** — セキュリティフロア: `~/.ssh/`、`~/.aws/`、`~/.gnupg/`、`~/.config/gcloud/`、`~/.env`、`~/.gitconfig`、`~/.npmrc`、`~/.pypirc`(`sherry.jsonc` の `yolo_deny_paths` で拡張可能)。ここでヒットした時点で拒否され、以降の層は越えられません: YOLO モード、allowlist のヒット、サブエージェントへの権限継承もすべてこのゲートで止まります。
3. **YOLO モード** — グローバル全許可。パスを返します。
4. **セッション allowlist** — 完全一致パスのエントリとディレクトリエントリ(末尾 `/`、そのディレクトリと配下すべてに一致)はセッション限定で、サブエージェントに継承されます。
5. **事前承認のないサブエージェント** — 拒否: サブエージェントが新しいパスを自己承認することはできません。
6. **メインセッション** — HITL インタラプト、`allowed_decisions: ["approve", "approve_dir", "yolo", "reject"]`:
   - `approve` — このファイルのみ許可(セッション限定、サブエージェントに継承);
   - `approve_dir` — ファイルが属するディレクトリ全体を許可(セッション限定のプレフィックス一致、サブエージェントにも継承);
   - `yolo` — すべての外部パスを恒久的に許可;
   - `reject` — アクセスを拒否。

`resolve_project_path()`(ROOT_DIR 側のフロー)では、パスはファイル I/O の前に3つの構造ゲートを通り、その後のすべてのオープンは最終コンポーネントがシンボリックリンクであることを拒否します(`O_NOFOLLOW`)。このモジュールはモデル可視パスを `ROOT_DIR` を含まない仮想パスとして描画もします。これらの機構と検索コンテインメントフィルタの詳細は §6、ツール実行前にパス引数をスクリーニングする `PathGuard` ミドルウェアは §7 にあります。

### 6. ファイルツールのパスゲート: 3つの構造ゲート、no-follow I/O、仮想パス

ファイルツールはサンドボックスプロセスに依存しません: すべてのプロジェクトパスは `agent/tools/pub_base/path_utils.py` がプロセス内で解決します。`resolve_project_path()` はツールがファイルシステムに触れる前に3つのゲートを順に適用し、拒否されたパスはツールの `except PathOutOfBoundsError` 分岐が §5 の外部パス HITL フローへ回します。

1. **文字列レベルの拒否(`_reject_traversal_input`)。** `~` プレフィックスまたは任意の `..` コンポーネントは、ファイルシステムアクセスの前に `PathOutOfBoundsError` で拒否されます。判定はコンポーネント単位(`Path(file_path).parts`)で、意図的に部分文字列判定にしていません。部分文字列判定は `foo..bar` や `配置..md` のような正当な名前を誤検出するためです。
2. **コンテインメント。** 相対パスはまず `ROOT_DIR` に結合され(`~` は事前展開)、次に `resolve()` が走ります。`resolved != ROOT_DIR and not resolved.is_relative_to(ROOT_DIR)` なら `PathOutOfBoundsError` を送出します。`ROOT_DIR` 自体は許可されます。
3. **シンボリックリンクループ検出(`_raise_if_symlink_loop`)。** `Path.resolve()` はシンボリックリンクループで黙って停止し、ループしているリンクをそのまま返します。解決後のパスがシンボリックリンクなら、`stat()` がその状態を `OSError(ELOOP)`(Linux/macOS、または Windows の `winerror` 1921)に写像して再送出します。後続で不可解に失敗させる代わりに、明示的なエラーにします。

**No-follow I/O(`_open_no_follow`)。** すべての読み書きは `os.open(path, flags | O_NOFOLLOW, mode)` で開くため、パスの最終コンポーネントがシンボリックリンクであってはなりません。解決とオープンの間に差し替えられたリンクは I/O を `ROOT_DIR` の外へリダイレクトできず、TOCTOU ウィンドウが閉じます。拒否は `OSError(ELOOP)` を送出し、Linux/macOS がネイティブに返す errno と同じです。Windows には `O_NOFOLLOW` がないため、ヘルパーは明示的な `path.is_symlink()` チェックにフォールバックし、同じエラーを送出します。`read_file`(読み取り)、`write_file`(書き込み、および `.py` の追記/整形フローの読み取り)、`patch_file`(読み取り + 書き込み)はすべてこれを通ります。

**仮想パス描画。** `to_virtual_path()` は `ROOT_DIR` 配下の実パスを仮想パス(`/src/main.py`)に写像します。`display_path()` は通常その仮想パスを返し、ターゲットがルート外または解決不能(`ValueError` / `OSError` / `RuntimeError` を捕捉)の場合は `real_path.name or "/"` にフォールバックします — したがって `ROOT_DIR` は決して漏れません。`safe_error_detail()` は `OSError.strerror`(例: `Permission denied`)または `UnicodeDecodeError.reason`(`invalid start byte`)のみを返します。それ以外の例外メッセージは意図的に破棄されます。一般的な例外テキストは実際のルートパスを埋め込む可能性があるためです(たとえば `Path.rglob` の途中で送出されたエラー)。残るのは例外型名だけです。正味の効果: モデル可視の結果とエラー詳細に実際のプロジェクトルートは含まれません。

**検索コンテインメント(`_stays_within_root`)。** `os.walk` はディレクトリのシンボリックリンクを辿りませんが、ファイルのシンボリックリンクは一覧に現れます。両検索モードはすべてのヒットを `_stays_within_root(candidate, root)`(`candidate.resolve().relative_to(root.resolve())`、`ValueError` / `OSError` / `RuntimeError` でスキップ)でフィルタするため、検索ツリーの外に解決されるシンボリックリンクは決して返りません — `/etc/passwd` へのファイルシンボリックリンクはスキップされます。検索ルートは常に解決済みです(プロジェクト内検索はさらに `ROOT_DIR` で制限されます)ので、allowlist 済みの外部ディレクトリ検索はそのまま機能します。

**スキャン境界。** 両モードは `TOOLS_TIMEOUTS`(`config/features/agent_side/tools_timeouts.py`)でスキャン自体も制限します: `file_tools_search_time_budget_s`(既定 5.0 秒)の期限切れで走査を停止し、`file_tools_search_max_matches`(既定 10,000)が収集ヒット数を上限化し、`file_tools_search_prune_dirs`(既定 `proc`、`sys`、`dev`)は `dirnames[:]` から除外されるため疑似ファイルシステムには決して降りません。打ち切られたスキャンは決して黙りません — JSON 結果に `scan_truncated: true`、`scan_stop_reason`(`time_budget` / `max_matches`)とヒントが付き、プルーニングが発生した場合は `pruned_dir_count` も付きます。呼び出し時点で既に予算を使い切っている場合は、どちらのエンジンも起動する前に拒否されます——ripgrep の watchdog だけでは先に終わる小さな木を完全な結果と誤報告してしまうためです——同じ `time_budget` マーカーを返します。ファイル名パターンは `fnmatch` を通り(ブレース展開なし)、展開数上限は不要です。

**deepagents 参考実装との設計差。** 参考実装はすべてのパスを仮想名前空間(`virtual_mode`)に固定することで、トラバーサルを設計上不可能にします。Sherry は代わりに実ファイルシステムパスを保持し(`prompt_builder`、スキルツール、terminal の cwd がすべて依存)、解決**後**にコンテインメント(上記の3ゲート)を適用し、`O_NOFOLLOW` で TOCTOU を閉じます。`BackendProtocol`、`CompositeBackend`、`StateBackend`、完全な仮想パス名前空間は意図的に採用していません。それはアーキテクチャの書き換えであり、Sherry にマルチバックエンドの用途がないためです。

### 7. `PathGuard` ミドルウェア

**モジュール：** `agent/middlewares/path_guard/core.py` · **クラス：** `PathGuard(AgentMiddleware)` · **フック：** `wrap_tool_call` / `awrap_tool_call` のみ

ファイルツールのゲートは、そこに到達した呼び出ししか守れません。`PathGuard` はメインエージェントチェーンで `ToolCallNormalize` の直後に登録される呼び出し地点のスクリーンです(`agent/core.py`)。リスト順が wrap フックの外側順になるため、`ToolGuardrails` の**内側**で実行されます(`ToolGuardrails` → `PathGuard` → ツール)。拒否は通常のエラー `ToolMessage` として ToolGuardrails に評価され、他のツール失敗と同じ扱いになります。worker / サブエージェントパイプラインには登録しません — 子ツールは自前のゲートを保ち、サブエージェントの外部アクセスはそもそも強制拒否です。

スクリーニングは意図的に保守的です：

- 引数名 `file_path` / `path` / `directory` / `dir` の文字列値のみを検査し、`scheme://` 形式の URL はスキップするため、非パス意味論をファイルシステムパスと誤読しません;
- `..` トラバーサルコンポーネントは共有の `has_traversal_component` 述語で拒否します — URL デコードとバックスラッシュ正規化を先に行うため、`%2e%2e` や `..\` はすり抜けられません。ドットのみのコンポーネント(`...`)もトラバーサルとして扱われます;
- `resolve_project_path()` が受け入れる値はそのまま通します;
- `ROOT_DIR` の外に解決される値は、ハード拒否フロアに当たらない限り通します: `_SYSTEM_DENY_PATHS`(`/etc/passwd`、`/etc/shadow`、`/etc/sudoers`)または YOLO 拒否リスト(`_is_yolo_denied`);
- それ以外の外部パスはツール自身の `resolve_external_path()` HITL フローに委ねます — ミドルウェアは引数を書き換えず、インタラプトも発生させないため、1回の呼び出しは承認の決定をちょうど1つだけ生みます(ツールは実行時に同じゲートを再実行するため、ここで介入すると決定が二重になります);
- 存在しない / 解決不能なターゲットと未知の例外クラスはツールに素通しし、エラーの表面化はツール自身に委ねます。

拒否時、`PathGuard` は警告を記録し、ツールを実行せずに構造化エラー `ToolMessage`(`status="error"`、元の `tool_call_id` とツール名を保持)を返します。

**コマンド文字列のスクリーニング。** `terminal(commands=…)` / `python_repl(query=…)` の文字列も、ハード拒否フロアと sherry 自身の読み書き許可リストに対して静的に検査されます。コマンドは `&&` / `||` / `;` / 改行で分割され、リテラルな `cd` ターゲットがセグメントごとに有効プロジェクトルートを更新し、相対ターゲットはそのルートに対して解決されます——未バインドのセッションは `resolve_default_project_dir()`（`SHERRY_PROJECT_DIR`）を既定にします。そのため `cd other_repo && >> app/core.py` は通りますが、`cd <ROOT_DIR> && > app/core.py` は依然として拒否されます。また OS サンドボックス無効/降級時の静的フォールバックとして、`.git/hooks`、`.git/config`、`.sherry`（または `SANDBOX_PROTECTED_SUBPATHS` 追加分）に解決されるコマンド書き込み先も拒否します。base64、シェル変数、実行時連結パスは静的スキャンを抜けられます。境界は引き続き OS サンドボックスです。

**第二の防衛線。** 4つのファイルツールは自前の `resolve_project_path()` / `resolve_external_path()` 呼び出しを保持しており、コード上で `# redundant: path_guard middleware handles this — kept as the second line of defense` と注記されています(`read_file`、`write_file`、`patch_file`、`search_files`)。ミドルウェアは自前のチェックを忘れたツールを拾う外側のスクリーンであり、ツールごとのゲートが引き続き権威で、外部パスは従来どおり人間の承認フローを通ります。ミドルウェア側の詳細: [Middlewares README §PathGuard](../../../agent/middlewares/README.ja.md#pathguard)。

### 8. ツール結果と人間メッセージの量の統治

サンドボックスは子プロセスが**何をできるか**を縛ります；併走する層がツール結果が**どれだけ運べるか**を縛ります。`ContextEvictionMiddleware`（メインエージェント・パイプライン）は 20 000 文字を超える汎用ツール結果を `SESSIONS_DIR/<session_id>/evicted/` へ退避し、グラフ state には head/tail プレビューと `read_file` ポインタだけを残し、`read_file` 出力を先頭 4 000 文字にスライスし、過大な（> 200 000 文字）末尾の人間メッセージも同じディレクトリへ退避します —— state は全文を保ち、切り詰めるのはモデルビューだけです。続いて P1-2 のオーバーフロー・テールクリップが LLM を呼ばずに末尾のツール結果をスタブ化し、あらゆるペイロードは MesMemory か退避ファイルから回収できます。詳細: [コンテキスト統治](../../context-governance/README.ja.md)。

## 📊 優先順位マトリクス

`agent/tools/pub_base/sandbox.py` 由来の権威ある表で、`tests/agent/tools/test_sandbox_matrix.py` がセルごとにテストします:

| # | ポリシー | `sandbox` フラグ | バックエンド可? | 呼び出し元スコープ | 結果 |
| :- | :------- | :--------------- | :-------------- | :----------------- | :--- |
| 1 | `required` | `True` | はい | すべて | バックエンドラップ内で実行 (list-exec、洗浄済み env) |
| 2 | `required` | `True` | いいえ | すべて | `RuntimeError` / ツールエラー、何も生成されない |
| 3 | `required` | `False` | (照会しない) | すべて | ツール層の `ToolException`、決して `GraphInterrupt` ではない、生成なし |
| 4 | `auto` | `False` | (照会しない) | メイン、非 YOLO | HITL インタラプト: 承認 → 実行(依然洗浄済み)、拒否 → エラー `ToolMessage` |
| 5 | `auto` | `True` | いいえ | メイン(非 YOLO) | 降格: まずサンドボックス迂回 HITL カード; 承認 → サンドボックスなし実行(env は洗浄済み)、拒否/ヘッドレス → 拒否。INFO はちょうど1件 |
| 6 | `off` | `True` / `False` | プローブしない | メイン | サンドボックスなし、承認なし、警告なし、そのまま実行 |

補足:

- `auto` + `True` + バックエンド利用可能はセル1と同じです: バックエンドラップ内で実行。
- 呼び出し元スコープのガードはポリシー処理の前に走るツール層の検査です: メイン以外のスコープ(`subagent`、`background`)からの `sandbox=False` 要求は、すべてのポリシーで `ToolException` として強制拒否されます。それらのグラフには承認インタラプトが存在しないためです。したがってセル4のインタラプトはメインスコープの呼び出しにだけ発生します。
- **PTC (`execute_code`)** は `sandbox` フラグを持たないため独立した行にしていません: どの実行も `sandbox=True` 列と同じ振る舞いです。`required` + バックエンドなしは `sandbox_unavailable` を返し(セル2相当、spawn 前に拒否)、`auto` + バックエンドなしは警告1件とともに降格し(セル5相当)、`off` は決して包みません。
