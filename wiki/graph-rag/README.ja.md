# GraphRAG パスクエリ

`multimodal_rag` スキルの LightRAG エンジンはエンティティと関係をベクトル類似度
で召回し、マルチホップの結合は LLM に委ねます。このページでは、その召回の上に
追加した明示的パス層、同時に入れた召回しきい値の調整、そしてスパース召回に
ついての調査結論（変更前後の実測値付き）を記録します。

## テナント別ストレージ

`LightRAG` と `RAGAnything` は作業ディレクトリを `runtime/session/tenant.py` で解決します。
`default` は従来の `SRC_DIR/rag/store` を使い、他のテナントは
`SRC_DIR/rag/<tenant>/store` とテナント固有の `output/` ディレクトリを使います。
テナントは fleet cell の `SHERRY_TENANT` から得て、`StateKey.TENANT_ID` として
セッションに結び付けられ、パス構築前に検証されます。`query`、`folder_index`、
`file_index` は共有プロセスの呼び出し元向けに明示的な `tenant` 引数も受け取ります。
CLI の `--tenant` フラグはありません。スキルの例は `asyncio.run(...)` を直接呼びます。

## 欠けていたもの

`graph_rag` 内の LightRAG にはパスアルゴリズムがありませんでした：
`query_nodes_by_vector` と関係召回はそれぞれ 1 回のベクトル検索
（既定 `top_k=40`）を実行して返すだけです。橋渡しエンティティが top-k の外に
落ちると、グラフに経路が存在しても「A と B の関係は？」を探索で答えることは
できません。いわゆる「マルチホップ」は候補集合上で LLM が推論する確率的事象で
した。

エンティティベクトルは純粋に稠密（`BGE-M3`、1024 次元）です。パッケージ内エンジン
にはスパース経路も BM25 フォールバックもありません。

## パス層

`skills/builtin/core/multimodal_rag/scripts/graph_rag/path_search.py` はスキル
側にあります（LightRAG 側には `operate.py` のディスパッチフックだけを
追加）：

- **端点解決** — コストの低い順に 3 段階：グラフノードの完全一致名 → グラフ
  ラベルの包含一致（`Kepler-7 launch pad` → `Kepler-7 Launch Pad`）→
  `compute_mdhash_id(..., prefix="ent-")` をキーにしたエンティティベクトル召回。
- **BFS** — 解決した端点間の全単純パスを最大 `max_depth=3` ホップまで列挙し、
  `(hops, -average edge weight)` で並べて `top_k_paths=10` に切り詰めます。
  パス内でノードは繰り返しません。全体の `max_visit_nodes` 予算と層ごとの
  `max_frontier` 上限が稠密グラフでの計算量を抑えます。
- **Beam フォールバック** — BFS が何も見つけないときだけ実行：双方向で
  embedding に導かれる beam（`beam_width=5`、`beam_max_hops=5`）が、各隣接
  ノードを「反対側端点へのコサイン類似度 + `0.2 × edge weight`」で採点し、最初の
  合流ノードで停止します。ベクトルは
  `SNKVVectorStorage.get_vectors_by_ids` から取得します。
- **整形** — LLM プロンプトには明示的なチェーン、各ノード・各エッジの説明、
  通過したエッジの元 chunk を渡します。構造化ペイロード（`entities` /
  `relationships` / `chunks` / `references`）は通常の召回データに
  `path_info` メタデータを添えて統合されます。

利用入口は 2 つです：

- `mode="path"` はパス検索だけを実行し、パスが無い場合は `hybrid` 召回に
  フォールバックするため、空のコンテキストで答えることはありません。
- 関係性を問う形の `mix` / `hybrid` クエリ（英・中・日・韓のパターン；
  `is_relationship_query`）は、パス節をコンテキストに自動で統合します。

数値はすべて
`config/features/agent_side/graph_rag_path.py::GRAPH_RAG_PATH` にあります。

## 召回しきい値

LightRAG の既定値はほぼ何でも通していました：`TOP_K=40`、`CHUNK_TOP_K=20`、
`COSINE_THRESHOLD=0.2`、そして `MIN_RERANK_SCORE` は無効。調整後の既定値は
`TOP_K=20`、`CHUNK_TOP_K=12`、`COSINE_THRESHOLD=0.4`、
`MIN_RERANK_SCORE=0.5` で、さらにグラフ規模の上限
`MAX_SOURCE_IDS_PER_ENTITY=50`、`MAX_SOURCE_IDS_PER_RELATION=50`、
`SOURCE_IDS_LIMIT_METHOD=FIFO`、`RELATED_CHUNK_NUMBER=5` を設定します。

これらは vendored パッケージのインポート**より前**に
`graph_rag/__init__.py` で設定します：`QueryParam` と LightRAG dataclass は
インポート時に環境変数をクラス既定値へ読み込むため、旧配置（`base.py` 自身の
LightRAG インポート後）では実際には一度も効いていませんでした。

## FTS5 エンティティハイブリッド検索

`entities_vdb` に任意指定の SQLite FTS5 シャドウインデックス
（`graph_rag/fts_shadow_index.py`）を追加しました。`_strip_bom`、関数名、
ファイル名などの短い識別子は完全一致の問題なので、FTS5 キーワード検索を
既存のベクトルコサインスコアと統合します。`relationships_vdb` と
`chunks_vdb` は意図的に純ベクトルのままです（散文には意味的類似が適しています）。

インデックスは `entity_name`、`content`、`keywords` を 2 つの FTS5 テーブル
（`unicode61` は ASCII 識別子、`trigram` は日本語/部分文字列用）にミラーし、
`SNKVVectorStorage.upsert()` / `delete()` 内で同期します。検索は
`GRAPH_RAG_PATH["fts_hybrid_enabled"]` で有効化します（既定 `false`）。重みは
`fts_hybrid_weight=0.4`、`fts_hybrid_vec_weight=0.6` です。FTS がヒットしない
場合は元のベクトル順に戻ります。統合結果は下流の `_get_node_data` が読む
ベクトル側メタデータ（`entity_name`、`content`、`source_id`）を保持します。

併せて 2 点を整理しました：

- `QueryParam.mode` から `bypass` を削除し（未知の mode は実行時に拒否）、
  `lightrag.py` の関連分岐を削除しました。
- 旧 `vendored_lightrag/` と `vendored_raganything/` を `graph_rag/` に統合しました。
  LightRAG はパッケージ直下（基底クラスは `lightrag_base.py`、Sherry アダプターは
  `sherry_adapter.py`）、RAG-Anything は `raganything/` にあります。裸の
  インポート名 `lightrag` / `raganything` は `sys.modules` 経由で従来どおり
  パッケージ内コピーを指します。

## スパース召回：実装しなかった理由

計画のスパース経路は embedding 層で塞がっています。
`models/embed_model/text/core.py::CustomEmbedding` は稠密ベクトルを 1 本だけ
返します——ローカルは llama.cpp `create_embedding`、リモートは OpenAI 互換の
`/embeddings` エンドポイントです。`SNKVVectorStorage` は単一の HNSW コサイン
インデックスしか持たず、`EmbeddingFunc` も `ndarray` を 1 つ返すだけです。
BGE-M3 のネイティブなスパース出力には `FlagEmbedding`（PyTorch と数百 MiB）
またはスパース対応エンドポイントが必要で、どちらもデスクトップ配布には不適切
です。希少な ID・バージョン文字列の召回は上記の FTS5 シャドウインデックスで
対応済みです。ネイティブな二重スパースインデックスは引き続き対象外です。

ローカル/リモートの選択は構築時の Strategy です: `build_embed_model` が
`_LocalEmbeddingBackend` または `_RemoteEmbeddingBackend` を注入し、ファサードは
委譲するだけです(2026-11-09 監査 M2)。リランカーも同じ形です
(`models/reranker_model` の `_LocalGgufBackend` / `_CloudBackend`、監査 H5)。

## 任意の embedding と劣化

`build_embed_model` は厳格なままです。`try_build_embed_model()` はこれを包み、リモート設定の欠落やバックエンド不在では `None` を返し、理由を `last_embed_error()` に記録します。劣化方法は利用側が決めます: RAG アダプタはストレージを開く前に `EmbeddingUnavailableError` で即座に失敗し、context-engine のメッセージ/メモリ索引はセマンティック経路をスキップして FTS 検索を維持します。RAG eval は `AnswerRelevancy` / `ContextPrecision` を外し、`embedding_available` と `skipped_metrics` を報告します。設定済みの呼び出し元は従来の厳格ファクトリのままです。

カバレッジ: `tests/models/test_embed_model.py`、`tests/models/test_embed_degradation.py`、`evals/graph_rag/metric_policy.py`。

## 任意の検索・由来拡張

すべての GraphRAG 拡張は `config/features/agent_side/graph_rag_path.py` の
`GRAPH_RAG_PATH` で**オプトイン**です。各スイッチは既定で元の動作を保つため、
明示的に有効化しない限りインデックスとクエリは変わりません。

| 設定キー | 既定値 | 有効時の効果 |
| :------- | :----- | :----------- |
| `path_score_threshold` / `flow_weight_alpha` / `flow_weight_beta` | `0.0` / `0.8` / `0.0` | G1：パスの絶対剪定と 1/degree フロー重み付け（既定は最短パス順位を維持）。 |
| `candidate_multiplier` | `1.0` | F1：rerank 前に `top_k × multiplier` 件を過剰取得し、`chunk_top_k` に切り詰め。 |
| `retrieval_granularity` | `"chunk"` | G3：`"auto"` はエンティティ要約を優先し、なければ chunk にフォールバック。 |
| `entity_type_normalization` | `False` | G5：エンティティ型を canonical 名に正規化（`company`/`person`/`product`/`location`）。FTS とベクトルはこの字段を読まない。 |
| `relation_temporal_filter` | `False` | Phase 3：history 以外のクエリで `invalid_at` 付きエッジを隠す。 |
| `episode_provenance` / `entity_resolution` | `False` | Episode ノードと `MENTIONED_IN` エッジ、および三段階（完全一致/あいまい/LLM）エンティティ重複排除。 |
| `rag_retrieval_provenance` | `False` | F4：検索由来 id を含む `rag_retrieval` trajectory イベントを発行。 |

常時有効だが無影響な追加：`relation_type` は抽出時に `RELATION_SCHEMA` へ分類されるが
`keywords` はそのまま（FTS/ベクトル検索に影響なし）、chunk sidecar は
`page_numbers`/`captions`/`summary_keyphrases` を保持でき、
`validate_embedding_vector()` は HNSW 登録前に非有限・ゼロ・次元不一致ベクトルを拒否します。
doc-status ストアは `integrity_digest()` と保持期間 `expires_at`/`get_expired_docs()` を提供し、
`transitive.py` と `temporal.py` はオプトイン呼び出し向けにスキーマ駆動の推移展開と
双時間ヘルパーを公開します。カバレッジ：`tests/skills/builtin/core/multimodal_rag/test_rag_enhancements.py`。

## 実測効果

`evals/graph_rag/multihop_bench.py` は、似た名前の妨害エンティティを含む
20 文書のコーパス（102 ノード / 106 エッジ）を索引し、6 問を評価します：
最短経路が 2-5 ホップの関係質問 4 問と、単一ホップの対照質問 2 問です。両方の
実行は**同じ**索引をクエリします。

| 指標（マルチホップ質問） | 変更前 `mix` | 変更後 `mix` | 変更後 `mode="path"` |
| :----------------------- | :----------- | :----------- | :------------------- |
| コンテキスト橋渡し召回   | 1.000        | 1.000        | 1.000                |
| 回答の橋渡し召回         | 0.875        | 1.000        | 1.000                |
| 全橋渡しを含む回答       | 0.750        | 1.000        | 1.000                |
| コンテキスト総文字数     | 155,720      | 87,351       | 23,834               |
| 単一ホップ対照の正解率   | 1.000        | 1.000        | 1.000                |

コンテキストは `mix` で `44%`、`mode="path"` で `85%` 縮小し、回答の橋渡し
召回は `0.875` から `1.000` に上がりました。同じグラフでのパス遅延は 1 クエリ
あたり `2-13 ms`（BFS `2-5 ms`、beam `11-13 ms`）で、BFS `500 ms`、beam `2 s`
の目標を大きく下回ります。beam は 3 ホップ BFS では見つからない 4・5 ホップの
チェーンを見つけたため、フォールバックとして既定で有効にしています。

単一ホップ RAGAS スイート（`evals/results/graph_rag/20261019_233415`）は
faithfulness、context recall、context precision を `1.000` に保ちました。
answer relevancy は `0.916` で、変更前の 2 回は `0.963` と `0.934`——実行間の
ばらつきの範囲内で、正しさの指標は変わっていません。

結論：変更前のパイプラインより優れているため、GraphRAG の計画文書 2 件は削除
しました。

## テスト

```bash
uv run --no-sync pytest tests/skills/builtin/core/multimodal_rag/test_path_search.py \
  tests/skills/builtin/core/multimodal_rag/test_path_query_integration.py \
  tests/skills/builtin/core/multimodal_rag/test_fts_hybrid.py -q
uv run --no-sync python evals/graph_rag/multihop_bench.py --modes mix,path
uv run --group evals python evals/evals.py graph_rag
```

単体テストはホップ保証、循環防止、パス上限、ラベルとベクトルによる端点解決、
beam フォールバックを固定します。統合テストは実 SNKV ストレージ上で LLM を
呼ばずに `mode="path"` と `mix` 自動統合を実行します。RAGAS スイートは単一
ホップ回答品質の回帰ゲートです。
