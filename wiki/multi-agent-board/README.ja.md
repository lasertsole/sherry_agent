# 永続ボードキューとカード間情報共有

[English](README.md) · [中文](README.zh.md) · [한국어](README.ko.md) · **日本語**

ボード層は Sherry の既存 TaskFlow、Subagent レジストリ、lane システム、協調ツールの上に、永続化されたセッション横断のタスクキューを追加します。**カード**は `kanban_tasks` の 1 行で、board worker は通常の `spawn_subagent_direct` 経路でそのカードを実行します。

## 概要

| コンポーネント | 用途 | ストレージ / 入口 |
| --- | --- | --- |
| ボードタスクキュー | セッション横断・手動作成・依存関係付きカード | `registry.db` の `kanban_tasks` / `kanban_dependencies` |
| ボードイベント | コメント、添付、ライフサイクル監査 | `kanban_events` |
| Board Dispatcher | 原子 claim + 既存 spawn の再利用 | `agent/tools/board/dispatcher.py` |
| タスク添付 | カード間の成果物パス受け渡し | `task_attachments` + `board_attachments/` |
| Worker コンテキスト | 境界付きの親カード/コメント/添付引き継ぎ | `agent/tools/board/context.py` |

列は `queued`、`running`、`blocked`、`done`、`cancelled` です（`ready` は状態から導出し、保存しません）。`running` はカーネル専用で、ユーザーは blocked カードの再キューや queued/blocked カードの取消を行えます。

## キュー、スコープ、Dispatcher

- すべての store/ツール/HTTP 呼び出しは `board_id` を必須とし、worker は `SubagentRunRecord.board_id` / `board_task_id` で自分のボードに紐付き、ボード間アクセスは拒否されます。
- `dispatch_once` は準備完了カードを 1 回の原子的 SQLite `UPDATE` で claim し、`functional_role`、任意の `expert_id`、`board_id`、`board_task_id` を渡して `spawn_subagent_direct` を呼びます。タスク文には `compose_board_task_prompt` でコンテキストを先頭付加します。
- 同時実行数とホスト負荷は既存の `LaneManager` と load gate に委ね、メモリ圧力ゲート、worker ハートビート、PID 指紋、新しい再試行ループは追加しません。
- 既存のサブエージェント sweeper（`agent/tools/subagent/registry/sweeper.py::_do_sweep`）が `process_board_queue` を呼び、実行中カードを `subagent_runs` / `task_flows` と照合し、準備完了の queued カードをディスパッチします。
- カードが `done` になると、照合処理が境界付きの `result` / `handoff` スナップショットを `kanban_tasks.metadata` に保存します。失敗した run はカードを `blocked` にし、手動再キューを待ちます。期限切れの未 spawn claim は live run を壊さずに回収されます。

## カード間コンテキスト共有

`build_board_worker_context` は次の 4 セクションを順に生成します。

1. `## Board Task` — board id、task id、タイトル；
2. `## Attachments` — このカードの永続添付パス；
3. `## Parent task results` — `done` の直接依存のみ。共有の水位クリップ（依存ごと 4 KB、合計 16 KB）を使用；
4. `## Comments` — このカードの最新コメント（20 件、各 1 KB、合計 8 KB）と短い `## Board Coordination` 説明。

`flow_id` を持つカードは TaskFlow の `## Upstream Results` / `## Input parameters` を重複注入しません。flow 内受け渡しは引き続き TaskFlow の責務です。

## ツールと HTTP

| 面 | 操作 |
| --- | --- |
| ツール | `board_create`、`board_list`、`board_move`、`board_dispatch`、`board_show`、`board_comment`、`board_attach` |
| HTTP | `GET/POST /board/tasks`、`GET/PATCH /board/tasks/:task_id`、`POST /board/tasks/:task_id/dispatch`、`POST /board/tasks/:task_id/comments` |
| 添付 | `board_attach` は `<registry-db-dir>/board_attachments/<board_id>/<task_id>/` にコピーし（1 ファイル 25 MB、1 回 20 ファイル）、`metadata["artifacts"]` を更新します |

`board_comment` は `kanban_events` にコメントを書くだけで、カード状態を変更しません。`board_show` は読み取り専用で、同じボードのカード詳細、コメント、親カード概要、添付パスを返します。コメントやカード内容は system prompt に注入されず、provider のプレフィックスキャッシュを安定に保ちます。

## 既存メカニズムとの関係

- **TaskFlow** は同一 flow 内の DAG、再試行、finish、検証ゲートを担当します。ボードタスクはその外側のセッション横断キューです。
- **既存の協調ツール**は分離したままです：`share_finding` / `peers_findings`（プロジェクト単位の FAIL/FACT/PATCH メモ）と `claim_scope`（advisory なパス宣言）は変更せず、board comment はカード単位の永続 handoff で `.sherry/coordination.db` と同期しません。
- **成果物ストア**（`pub_base/artifact_store.py`）はセッション単位のメディア保存であり、ボード添付はタスク単位のファイル受け渡しで、`sherry-artifact://` と混用しません。
- **共有ワークスペース**は `writable_dirs`、`file_write_lock`、二層 CAS を再利用し、新しいディレクトリロックを追加しません。
- **プロジェクト単位の findings** は（有効時）`share_finding` / `peers_findings` を唯一のチャネルとし、board comment はカード単位の handoff に限定します。root カードを別の findings 掲示板にはしません。

## 設定とソース

- 設定：[`config/features/agent_side/board.py`](../../config/features/agent_side/board.py)（`BOARD["claim_ttl_seconds"]`）。
- キュー実装：[`agent/tools/board/`](../../agent/tools/board/)、[`agent/tools/taskflow/clip.py`](../../agent/tools/taskflow/clip.py)。
- テスト：[`tests/agent/tools/board/`](../../tests/agent/tools/board/)。
