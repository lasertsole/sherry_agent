# 専門家チームモード

[English](README.md) | [中文](README.zh.md) | 日本語 | [한국어](README.ko.md)

専門家チームモードは Sherry の第 2 のプロダクトモードです。あなたはホストと対話し、ホストがリクエストを分解して登録済み専門家に割り当てます。各専門家はフルスタックの Sherry agent です。ホストは調整と統合を行い、専門家が作業します。

## なぜチームか

単一のメイン agent は 1 モデル・1 人格です。チームはコーディネーターを追加し、複数の専門家（それぞれ独自の人格・モデル・スキル・MCP server を持つ）にリクエストを分配して結果を統合します。価値は分業と、専門家間で既存の TaskFlow エビデンスゲートを再利用することです。

Mode 1（直接対話）は変更なしです。セッションはチームに明示的にバインドされた場合のみホスト人格を獲得します。

## アーキテクチャ

既存 agent に追加的な 3 層：

```
ユーザー -> ホストセッション（TEAM_HOST_PROMPT 経由の調整人格）
     -> ホスト TaskFlow（step が expert=名前 を保持）
     -> taskflow_dispatch -> _resolve_expert -> 専門家サブエージェント
     -> wait_all -> resume -> finish -> ホストが統合
```

専門家レジストリ（`APP_HOME/experts/*.json`）が唯一の情報源です。チームは名前で専門家を参照し、1 つの定義が複数のチームにサービスを提供します。

## ライフサイクル

1. セッションをチームにバインドしてチームセッションを作成します。
2. ユーザー要求はホストセッションに届き、そのシステムプロンプトに調整人格が付与されます。
3. ホストは割り当てごとに 1 step の TaskFlow を作成し、花名冊から `expert` を指定します。
4. `taskflow_dispatch` が各専門家の人格/スキル/モデル/タイムアウト/ターン上限を解決しサブエージェントを spawn（SUBAGENT lane、並列）。
5. `taskflow_wait_all` が全 step の完了を待ち、ホストが結果で resume して finish（エビデンスゲート + 単層 PTC/LDW コンパイル）。
6. ホストが単一の回答に統合します。

## ホスト人格

ホストは調整人格を持つフルスタックのベース agent で、メンバーの作業は行いません。人格は opt-in です：`team_host_context()` が `DEFAULT_HOST_PROMPT`（またはチーム固有の host 文字列）を解決し、`bind_team_session()` がそれをセッションの `TEAM_HOST_PROMPT` 状態キーへ書き込み、プロンプトキャッシュを無効化します。キーのないセッションは Mode 1 プロンプトとバイト単位で同一です。

## 専門家とチーム

専門家は永続エンティティ（`ExpertConfig`）：人格プロンプト、モデル、思考レベル、機能ロール、深度、スキル、MCP server、ツール allow-list、step タイムアウト、ターン上限。チームは花名冊（`TeamConfig`）：host 文字列、メンバー 전문家名、reusable フラグ。専門家ごとの `team_count` は全チームから算出され、ライブラリ UI と削除ガードに使われます。

## 2 層 TaskFlow の決定

計画の Kill criteria により、2 層 TaskFlow（ホスト flow + 専門家内側 flow）は**実装しませんでした**。TaskFlow ツールの `main_only` タグは上書き不能なセキュリティゲートです：権限昇格（memory/skill_manage/sessions_kill）を防ぎ、spawn 深度のハード上限を守ります。サブエージェントにネストした flow を作らせると共有 flow 状態を操作でき、無限再帰 / lane 枯渇のリスクがあります。提供形態は単層で、ホストが flow を保持し、専門家は CompletionJudge で判定される単 step サブエージェントです。既存テストが「TaskFlow ツールは全サブエージェントに不可視」という不変条件を固定しています。メイン agent のレジスタを共有しないサンドボックス化された flow 状態ができた場合のみ再検討します。

## セッションバインド

`POST /teams/session {session_id, team}` でバインド、`GET /teams/session?session_id=…` で読み取り、`DELETE /teams/session` で解除します。バインドは次のターンからホスト人格を適用し、解除はセッションを通常の Mode 1 に戻します。ホストは既存の TaskFlow ツールで作業を割り当てます。新しいディスパッチプロトコルはありません。

## API

`GET|POST /experts`、`PUT|DELETE /experts/:name`、`GET /experts/one`；`GET|POST /teams`、`PUT|DELETE /teams/:name`、`GET /teams/one`、`GET /teams/host-context`。クライアント store は live-first かつ fail-open の mock フォールバックなので、バックエンドに到達できないパッケージ版でも専門家ライブラリは利用可能です。

## 設定

`EXPERTS_DIR = APP_HOME/experts` と `TEAMS_DIR = APP_HOME/teams` は遅延作成されます。ホスト人格は永続レジスタの per-session 状態キー（`team_id`、`team_host_prompt`）で、再起動後も保持され、解除時に消去されます。DB 移行は不要です。チーム/専門家データは JSON、step の `expert` フィールドは TaskFlow 状態 blob にあります。

## テストとゲート

バックエンド：`tests/agent/tools/test_expert_registry.py`、`test_team_registry.py`、`tests/server/trigger/http/test_expert_team_api.py`、`tests/workspace/test_team_host_prompt.py`。フロントエンド：team store、一覧/編集パネル、locale スイート。全回帰、docs ゲート、packaged E2E はグリーンを維持し、Mode 1 と TaskFlow/subagent スイートは変更なしである必要があります。
