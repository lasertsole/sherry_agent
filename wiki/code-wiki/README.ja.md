# Code Wiki Export Layer

**English** · [中文](README.zh.md) · [한국어](README.ko.md) · [日本語](README.ja.md)

> `code_wiki` スキルの設計資料：code_intel SQLite インデックスが LLM 呼び出しなしで
> 安定した markdown wiki になる仕組み。

情報源：`skills/builtin/code_wiki/scripts/core.py`、
`skills/builtin/code_wiki/scripts/__main__.py`、
`skills/builtin/code_wiki/SKILL.md`。

## Deterministic export

`export_wiki_from_index()` はインデックスのシンボルと辺から README、アーキテクチャ、
モジュールページ、図、`index.md`、`log.md`、`SCHEMA.md`、
`.codewiki-state.json` を生成します。

| CLI flag | API kwarg | Effect |
| --- | --- | --- |
| `--target` | `output_root` | 対象リポジトリ外の出力ルートを明示指定 |
| `--clean` | `clean` | 新しい出力に存在しないモジュールページを削除 |
| `--link-style` | `link_style` | `markdown` の相対リンクまたは旧式 `wikilink` |
| `--chapter-mode` | `chapter_mode` | フラットなページではなく `modules/<name>/README.md` を出力 |
| `--incremental` | `incremental` | sources が変化したモジュールだけ再生成 |
| `--allow-repo-target` | `allow_repo_target` | 対象リポジトリ内への書き込みを許可 |

```bash
python -m skills.builtin.code_wiki --repo-root . --target wiki/demo \
  --link-style markdown --chapter-mode --clean --incremental
```

## Module page readability

モジュールページには `## Overview`、`## Typical Flow`、`## Design Notes` が
含まれます。`_module_kind_summary()` と `_module_call_chains()` がシンボル種別、
モジュールの出入辺、記録済みの呼び出し辺からこれらを決定的に生成します。
`export_wiki_from_index()` は決定的なままです：モジュール内に呼び出し辺が
なければ呼び出し経路をでっち上げずにその旨を明記し、`index_truncated` は
サンプリング上の注意を追加します。ハブと呼び出し経路は別の全インデックス
ビュー（`_NARRATIVE_SYMBOL_CAP`）を使うため、出力シンボル上限に制限されず、
ページに `Graph source` として出典を明記します。

## Link styles and chapter mode

既定の `markdown` スタイルは相対リンクを出力し、`wikilink` は旧式の
`[[page]]` 形式を保持します。チャプターモードは `modules/<name>/README.md` を
出力するため、`scripts/sync_wiki.py::discover_chapters` が直接読み取れます。

## Verification gates

| Gate | Advisory command | Strict behaviour |
| --- | --- | --- |
| `check_wiki_verify.py` | `python scripts/checks/check_wiki_verify.py wiki` | ソース欠落、未知の Mermaid シンボル、不正なフェンス、wikilink 残存で失敗 |
| `check_wiki_staleness.py` | `python scripts/checks/check_wiki_staleness.py wiki` | `git diff` が出力ソースの変化を示すと失敗 |
| `check_mermaid.py` | `python scripts/checks/check_mermaid.py` | Mermaid 構文エラーで失敗 |

## Incremental and staleness

`--incremental` は前回の `source_sha` を読み、`git diff --name-only` で変更経路を
求め、`sources` がその集合と交わるモジュールページだけを書き換えます。
入口ページ、図、`.codewiki-state.json` は常に再生成されます。git 履歴が
ない場合は全体再生成にフォールバックします。

## LLM prose contract

`SKILL.md` の Step 0.5 では、Purpose、Entry points、Mechanism、Pitfalls、Related
の順で記述し、非決定的な主張には `source:file:line` を付け、ページを 200 行以内に
抑え、完了報告前に両方の検証ゲートを実行する必要があります。

## 劣化境界

`export_wiki_from_index` は中止せずに段階的に劣化します。索引が読めない場合は
`fallback: true` と `index_unreadable` を返し、不正な出力上限には安全な既定値を使い、
`_clean_stale_modules` は一つの削除失敗を記録して残りを続行します。モジュールページが
一つ失敗してもそのページだけを飛ばし、残りは書き込みます。図や入口ページの
生成に失敗した場合はプレースホルダーを出します。補助ページ
（`index.md`、`log.md`、`SCHEMA.md`）と `.codewiki-state.json` の失敗は `errors` に記録され、
レポートは `degraded: true` を設定します。CLI は構造化 JSON を維持し、
テキストモードでは致命的でないエラー数を表示します。すべての層はリポジトリ共通の
Loguru ロガー（`from loguru import logger`）で記録します。開始・件数・成功要約は
`debug`、回復可能なスキップ・劣化は `warning`、設定や CLI の致命的な失敗は `error` です。
