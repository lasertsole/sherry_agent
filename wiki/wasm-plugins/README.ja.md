# 🧩 WASM プラグイン宿主

[English](README.md) · [中文](README.zh.md) · [한국어](README.ko.md) · **日本語**

> Sherry が WebAssembly 経由でプロセス内においてサンドボックス化されたクロスランゲージ関数を実行する仕組み：ケーパビリティ制御の host 関数、2 つの呼び出し規約、fuel/メモリ/時間上限、管理 API とアセットライブラリ UI。

単一の情報源：`agent/tools/wasm_plugin/`（`host.py`、`discovery.py`、`security.py`、`tool.py`、`metadata.py`）、`config/features/infra_side/wasm_plugins.py`、`config/path.py`、`server/service/wasm_plugin_service.py`、`server/trigger/http/wasm_plugins.py`、`client/app/composables/bridge/wasm-plugins.ts`、`client/app/pages/home/components/asset-library/WasmPluginsTab.vue`、`WasmPluginDetail.vue`、および `docs/wasm-plugins/`（開発者ガイドとテンプレート）と ADR-0006。

## 🎯 概要

WASM プラグインは**スキル**（コードなし）と **MCP サーバー**（外部プロセス）の間の拡張レイヤーです：**プロセス内**で動作し、**クロスランゲージ**で、**既定では権限なし**です。宿主は `wasmtime` を組み込み、サンドボックス内でコンパイル済みモジュールを実行します。モデルには `wasm__<name>` という通常のツールとして見えます。

| 属性 | スキル | WASM プラグイン | MCP サーバー |
| :--- | :--- | :-------------- | :----------- |
| 実行形態 | プロンプト文字列 | プロセス内サンドボックス | 外部プロセス |
| 言語 | Markdown | 任意の WASM ターゲット | 任意（stdio/HTTP） |
| 権限 | 不要 | ケーパビリティ制御 | プロセス単位 |
| 失敗の影響範囲 | なし | 単一プラグイン | 単一サーバー |

各プラグインは `APP_HOME/wasm_plugins/<name>/` 配下の自己完結ディレクトリです：

```text
APP_HOME/wasm_plugins/<name>/
├── plugin.json     # manifest：ツール名/説明/引数 schema/ケーパビリティ
└── module.wasm     # コンパイル済み WASM バイナリ（先頭バイトは \0asm 必須）
```

ツール名は `wasm__<name>` として登録され、メインエージェントとサブエージェントの両方で利用できます（manifest の `metadata.scope` で絞り込み可）。検出や呼び出しに失敗したプラグインはスキップまたはエラー分離され、エージェント全体を止めることはありません。

## ⚙️ 設定

グローバルなガードレールは `WASM_PLUGINS` TypedDict（`config/features/infra_side/wasm_plugins.py`）にあり、環境変数から読み込まれてハード上限にクランプされます。

| フィールド | 意味 |
| :--------- | :--- |
| `enabled` | 宿主全体のオン/オフ。 |
| `default_timeout_ms` / `max_timeout_ms` | 1 呼び出しの壁時計予算とその上限。 |
| `memory_limit_mb` / `max_memory_mb` | リニアメモリ上限とその天井。 |
| `fuel_per_ms` / `max_fuel` | タイムアウトから導出される命令 fuel 予算。 |
| `max_module_bytes` / `max_result_bytes` | アップロード/結果のサイズ制限。 |

マネージャーはプラグインを `WASM_PLUGINS_DIR` 配下に保存し、`.state.json` で有効/無効マップを管理します。manifest の `abi` はあくまでヒントであり、宿主はモジュールの**実際のエクスポート**から呼び出し規約を選びます。

## 🔌 2 つの ABI

| ABI | モジュール エクスポート | 入力 | 出力 |
| :-- | :---------------------- | :--- | :--- |
| WASI stdio（既定） | `_start` | args JSON を stdin へ | result JSON を stdout へ |
| カスタム host ABI | `run_tool(ptr, len)` | args JSON をリニアメモリ `ptr..ptr+len` へ | `host.host_return(ptr, len)` を呼ぶ |

カスタム ABI の host 関数は、manifest が対応するケーパビリティを宣言したとき**のみ**注入されます。

| 関数 | シグネチャ | ケーパビリティ |
| :--- | :--------- | :------------- |
| `host_return` | `(ptr: i32, len: i32) -> ()` | 常に利用可 |
| `host_log` | `(ptr: i32, len: i32) -> ()` | 常に利用可 |
| `host_read_file` | `(path_ptr, path_len) -> i32` | `fs_read` |
| `host_write_file` | `(path_ptr, path_len, data_ptr, data_len) -> ()` | `fs_write` |
| `host_http_get` | `(url_ptr, url_len) -> i32` | `http` |
| `host_env_get` | `(name_ptr, name_len) -> i32` | `env` |

読み取り系関数はリニアメモリの固定オフセット `1048576`（1 MiB）にバイトを書き込み、バイト数を返します。パスは **guest 絶対パス**（`/src/foo.py`）で、宿主は manifest glob で検証し、範囲外は拒否します。

manifest はツールとそのフェンスを宣言します：

```json
{
  "name": "ast-analyzer",
  "version": "1.0.0",
  "description": "Parse and analyze AST of source files",
  "abi": "custom",
  "module": "module.wasm",
  "args_schema": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
  "capabilities": {"fs_read": ["/src/**"]},
  "metadata": {"concurrent_safe": true, "idempotent": true},
  "timeout_ms": 5000,
  "memory_limit_mb": 64,
  "fuel": 50000000
}
```

`capabilities` は既定で空です。`fs_read` がなければ `host_read_file` はなく、`http` がなければネットワークには一切接続できません。`metadata` は保守的なツール既定値（並行/冪等/圧縮）を上書きします。

## 🔒 セキュリティモデル

- **既定で拒否**——未宣言のケーパビリティには host 関数が存在しません。
- **glob 検証**——パスをセグメント単位で照合（`**` はディレクトリをまたぎ、`*` はまたがない）；`..`、相対パス、NUL を拒否。
- **WASI preopen**——宣言されたディレクトリのみ preopen；読み取り専用付与では書き込み可能 preopen を作りません。
- **三重上限**——fuel + メモリ + タイムアウト、いずれかで呼び出しを停止。
- **lane 制御**——呼び出しは `MAIN` lane スロットを取り、並行制御を迂回できません。
- **失敗分離**——1 プラグインの読み込み/呼び出し失敗は他プラグインやメインフローに影響しません。
- **常にサンドボックス**——WASM ツールは `sandbox=False` バイパスを受け付けません：ケーパビリティ制御自体がサンドボックスであり、`SandboxGuardMixin` の OS サンドボックス経路は適用されません。

宿主は `wasmtime` 51 の 2 つの落とし穴を回避しています：`Module.from_file` はバイトを wat2wasm へ転送するため（バイナリモジュールは `Module(engine, bytes)` を使う必要がある）、またモジュール級 `FuncType` は engine をキャッシュし、engine をまたぐ再利用はネイティブ abort を起こすため、呼び出しごとに `ValType`/`FuncType` を再生成します。Python 例外が host callback の FFI 境界を越えることはなく、コールバックがエラーを記録し、モジュール終了後に宿主が送出します。

## 🌐 HTTP API

| メソッド | パス | 用途 |
| :------- | :--- | :--- |
| GET | `/wasm-plugins` | プラグイン一覧 |
| GET | `/wasm-plugins/<name>` | manifest を読む |
| POST | `/wasm-plugins/upload` | `plugin.json` + `.wasm` をアップロード |
| POST | `/wasm-plugins/<name>/toggle` | 有効/無効 |
| DELETE | `/wasm-plugins/<name>` | 削除 |
| POST | `/wasm-plugins/<name>/test` | JSON 引数でテスト実行 |

フロントエンドの入口はアセットライブラリ → **WASM プラグイン** tab（`WasmPluginsTab.vue` + `WasmPluginDetail.vue`）で、一覧・アップロード・有効/無効・削除・更新・詳細でのテスト実行ができます。

## 🧪 テスト

`tests/agent/tools/wasm_plugin/` は WAT 生成 fixture でセキュリティ glob、検出/検証、host ABI、リソース上限をカバーします。`tests/server/service/test_wasm_plugin_service.py` は staging インストール、一覧/有効/無効/削除、テスト実行の分離を、`tests/server/trigger/http/test_wasm_plugins_api.py` は擬似 Robyn リクエストで各ハンドラーを駆動します。完全な Python およびフロントエンド ゲートは CI で実行されます。

## 📁 ファイルマップ

| 領域 | パス |
| :--- | :--- |
| 宿主ランタイム | `agent/tools/wasm_plugin/host.py` |
| 検出/検証 | `agent/tools/wasm_plugin/discovery.py` |
| ケーパビリティモデル | `agent/tools/wasm_plugin/security.py` |
| ツールラッパー/lane | `agent/tools/wasm_plugin/tool.py` |
| 設定登録 | `config/features/infra_side/wasm_plugins.py` |
| 管理サービス | `server/service/wasm_plugin_service.py` |
| ルート | `server/trigger/http/wasm_plugins.py` |
| フロントエンド | `client/app/composables/bridge/wasm-plugins.ts`、`asset-library/WasmPluginsTab.vue` |
| SDK/テンプレート | `docs/wasm-plugins/`、`docs/adr/0006-*.md` |
