# 🧠 LLM Wiki グラフ層

[**English**](README.md) · [中文](README.zh.md) · [한국어](README.ko.md) · **日本語**

> `llm_wiki` スキルの設計資料：明示的グラフ、マルチモーダル ingest、グラフ
> アルゴリズムのクエリが、markdown ナレッジベースを変えずにどう共存するか。

情報源：`skills/builtin/llm_wiki/scripts/{core,ingest,search,graph,graph_query,maintenance,entities,contradictions,export}.py`、
`skills/builtin/llm_wiki/SKILL.md`、
`config/features/infra_side/skills_tooling.py`。

## markdown が唯一の情報源

wiki は相互リンクされた markdown ファイルの集合のままです。グラフは**派生**
です：`scripts/graph.py` が `wikis/llm-wiki/.wiki_graph.db`（破棄可能、markdown
から再構築）に `wiki_nodes`、`wiki_edges`、`wiki_graph_meta`、任意の意味検索用
`wiki_node_vectors` の 4 テーブルを書きます。既定のルートは `APP_HOME/wikis/llm-wiki/` です。パス解決は省略可能な
`tenant` を受け取り、`default` は従来のルートを使い、他のテナントは
`APP_HOME/wikis/llm-wiki/<tenant>/` に解決され、読み書き前に検証されます。
`init_wiki()` は旧
`src/data/wiki/` の内容を移行し、スキャンは `.codewiki-state.json` を持つ
code_wiki ツリーを除外します。`scripts/maintenance.py` が決定的な索引再構築、
ログローテーション、完全性・陳腐化ページ検査を提供します。`save_source`、`search_wiki`、`init_wiki`、`lint_wiki` は位置引数の互換性を保ち（L1）、
末尾に省略可能な `tenant` 引数が追加されただけです。グラフは追加レイヤーです。

| 辺の来源 | `edge_type` | confidence |
|----------|-------------|------------|
| `[[Wikilink]]` | `wikilink` | `EXTRACTED` |
| `[[Target|INFERRED]]` | `wikilink` | `INFERRED` |
| `[inline link](...)` | `inline_link` | `EXTRACTED` |
| `` `code span` `` の言及 | `mention` | `EXTRACTED` |
| frontmatter `extracted_relations` | その関係の `type` | その関係の `confidence` |

`build_wiki_graph(force=False)` はファイル `mtime` で増分更新します：未変更
ファイルはスキップ、変更ファイルの辺は置換、削除ファイルはノードと接する全辺を
削除します。`|EXTRACTED` は明示可能で、接尾辞は任意です（通常の wikilink は
EXTRACTED）。任意の `extracted_entities` はノードを追加し、
`extracted_relations` は型付き辺を追加します。

## マルチモーダル ingest

`scripts/ingest.py::save_binary_source(content_bytes, content_type, ...)` は
`save_source`（テキストのみ、不変）の隣の追加バイナリ経路です：

| `content_type` | 抽出器 | `raw/` カテゴリ |
|----------------|--------|-----------------|
| `pdf` | pypdf → pdftotext → mineru | `papers` |
| `image` / `png` / `jpg` | `image_to_text`（`itt`） | `assets` |
| `audio` / `mp3` / `wav` | `speech_to_text`（`stt`） | `transcripts` |
| `video` / `mp4` / `mov` | `video_text_to_text`（`vtt`） | `transcripts` |
| `docx` | 標準ライブラリ ZIP + `word/document.xml` | `articles` |
| `xlsx` | 標準ライブラリ ZIP + sharedStrings/sheet XML | `articles` |
| `md` / `txt` | デコード | `articles` |

auxiliary-LLM のセマンティック抽出が entities/relations を取り（fail-open——
provider 障害時は空リスト）、追加 frontmatter 付きの markdown ソースを書き、
グラフを更新します。`pypdf` / `python-docx` / `openpyxl` が無くても呼び出しは
失敗しません：標準ライブラリのリーダーと pdftotext/mineru の連鎖が退化します
（L5）。

`save_source` と `save_binary_source` は意味抽出の前に SHA-256 で重複を確認し、
`auto_maintain=True` で `log.md` の追記、`index.md` の再構築、ログローテーションを
fail-open で行います。`save_search_result(url, content, query=...)` はウェブ結果を
`source_url`、`research_query`、`source_type: web_search` の frontmatter を持つ
通常のソースとして保存し、同じ ingest 維持経路をたどります。

## グラフクエリ

`scripts/graph_query.py` が読み取り側を公開します：

| 関数 | 返すもの |
|------|----------|
| `path(a, b, max_depth=5)` | 最短の無向パス + 各ホップの辺種別/confidence |
| `god_nodes(limit=10, relevance_weighted=False)` | 次数順のノード。任意で confidence 重み付け |
| `explain(name, relevance=False)` | 隣接ノード、方向、辺種別、confidence、来源ファイル |
| `communities()` | networkx Louvain クラスタ。networkx 無しなら連結成分 |
| `relevance_score(a, b)` | 直接リンク、出典重複、Adamic-Adar、型親和性 |
| `query_graph(question, sources_only=False, semantic=False)` | トークン検索 + 任意の source-only とベクトル検索 |

`search_wiki(keyword)` は grep 経路のままで、リテラル文字列向けです。関係を問う
質問には `query_graph` を推奨します。トークン化は依存なし（jieba 不要）で、
wiki グラフは code_intel / graph_rag と意図的に統合しません——各グラフは自分の
ストレージとクエリ言語に最適化されています。

## 検索、lint、CLI

`search_wiki(keyword, *, type=None, tag=None, confidence=None, limit=20)` は grep
経路を維持しますが、グラフ DB があれば次数で命中を並べ替え、隣接ノードも返します。
`relevance_score` の重みは `SKILLS_TOOLING["llm_wiki_relevance_weights"]` にあり、
既定の並び順は変わりません。`query_graph(..., sources_only=True)` は source
ノードだけを残し、`semantic=True` は `wiki_node_vectors` から検索して RRF で
トークン結果と統合します。どちらも opt-in で、embed が使えなければ fail-open
です。`python -m skills.builtin.llm_wiki` は `init`、`ingest`、`search`、`lint`、
`graph`、`index`、`log`、`contradictions detect`、`export` を提供します。`lint_wiki(format="text"|"markdown")` は
重大度ごとにレポートを描画し、`scripts/checks/check_llm_wiki.py` は advisory CI
ゲートとして動作し、`--strict` は High 検出で失敗します。

## lint のグラフ指標

`lint_wiki()` は元のレポートを保ち、`graph` ブロックを追加します：連結性
（`components`、`largest_component`、`isolated_nodes`）、`EXTRACTED` /
`INFERRED` の比率、`low_confidence_pages`（推定辺が
`wiki_lint_low_confidence_ratio` 以上のページ）、`god_nodes` 上位 10。グラフ節は
fail-open で、構築失敗時は `available: false` を報告し、元の 10 チェックを壊し
ません（L7）。lint は inline link、tag taxonomy、crossref（`crossref_issues`）、
raw 出典の provenance（`provenance_issues`）も検証しつつ、元のレポート形式は
維持します。Mermaid 構文は `scripts/checks/check_mermaid.py` が
`mermaid.parse()` で個別に検証します（ブラウザ不要）。`--strict` は解析エラーで
失敗します。

## 名前空間、stub、公開

すべての CLI サブコマンドは `--tenant` に加えて `--name <wiki>` を受け取ります。
名前空間は `APP_HOME/wikis/llm-wiki-<wiki>/`（または
`<override>/llm-wiki-<wiki>/`）に解決され、ページ・グラフ DB・ログが分離します。
既定のルートは変わりません。プログラムからは `set_wiki_namespace()` /
`reset_wiki_namespace()` を使えます。

バイナリ ingest は `extracted_entities` から冪等に `entities/` ページを生成します
（L11）。`entity_type` と引用付きの `summary` を持つ frontmatter、`_one_line()` が
抽出フィールドから作る `## Summary` / `## Evidence` 節、出典へのバックリンク、
「要確認」の印を持ちます。要約や根拠がない場合の代替文は決定的で、モデルを
呼び出しません。既存ページは上書きしません。`enrich_entity_pages()`（CLI
`enrich --max-pages N`）は自動生成ページだけを auxiliary LLM で拡張し、
手動編集ページはスキップし、モデル失敗時は fail-open です。`detect_contradictions()` は `topic` frontmatter（なければディレクトリ）
でページを grouping し、auxiliary LLM に直接矛盾だけを判定させ、対称的な
`contradictions` / `contradiction_notes` frontmatter を冪等に書き込みます。
`dry_run=True` はレポートのみです。

`export_wiki(target, mode="github"|"repo", clean=False, include_raw=False)` は
ソース wiki の外に決定的なスナップショットを書きます。GitHub モードは
`Home.md` とフラット化したページ名を生成し、repo モードはパスを保持して
`scripts/sync_wiki.py::discover_chapters` が公開できる `README.md` 章エントリを
追加します。内部リンクは公開先のページ名へ書き換えられます。

## 劣化境界

`skills.builtin.llm_wiki.scripts` は各モジュールを独立して読み込みます。壊れた
モジュールは劣化した stub となり、インポート全体は失敗しません。省略可能な
`numpy`、`yaml`、`atomic_write_text` にはローカル代替があり、ベクトル検索は無効化され、
frontmatter は JSON を使い、書き込みは `Path.write_text` に切り替わります。
`ingest`、`entities`、`enrich`、`graph`、`graph_query`、`search`、`maintenance`、
`export`、`contradictions` は壊れたファイルやページ一つでバッチ全体を止めません。
CLI は不正な名前空間やコマンド失敗時に `success: false` 付きの構造化 JSON を返します。
すべての層はリポジトリ共通の Loguru ロガー（`from loguru import logger`）で記録します。
開始・件数・成功要約は `debug`、回復可能なスキップ・劣化は `warning`、設定や CLI の致命的な失敗は `error` です。

## テスト

| 範囲 | テスト |
|------|--------|
| グラフ構築、confidence タグ、増分再構築 | `tests/skills/builtin/llm_wiki/test_graph_build.py` |
| path、god nodes、explain、communities、自然言語クエリ | `tests/skills/builtin/llm_wiki/test_graph_query.py` |
| バイナリ ingest と office リーダー | `tests/skills/builtin/llm_wiki/test_binary_ingest.py` |
| lint のグラフ指標 | `tests/skills/builtin/llm_wiki/test_lint_graph.py` |
| グラフ対応検索と CLI | `tests/skills/builtin/llm_wiki/test_search.py`、`tests/skills/builtin/llm_wiki/test_cli.py` |
| relevance、source-only、意味検索 | `tests/skills/builtin/llm_wiki/test_graph_query.py`、`tests/skills/builtin/llm_wiki/test_embedding_recall.py` |
| advisory lint ゲート | `tests/scripts/test_check_llm_wiki.py` |
| 名前空間とエンティティ stub | `tests/skills/builtin/llm_wiki/test_namespace_stubs.py` |
| 矛盾検出 | `tests/skills/builtin/llm_wiki/test_contradictions.py` |
| wiki 公開 | `tests/skills/builtin/llm_wiki/test_export.py` |
| 層ごとの劣化 | `tests/skills/builtin/llm_wiki/test_degradation.py` |
