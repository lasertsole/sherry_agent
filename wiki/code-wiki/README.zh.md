# Code Wiki Export Layer

**English** · [中文](README.zh.md) · [한국어](README.ko.md) · [日本語](README.ja.md)

> `code_wiki` 技能的设计说明：code_intel SQLite 索引如何在不调用 LLM 的情况下
> 变成稳定的 markdown wiki。

事实来源：`skills/builtin/code_wiki/scripts/core.py`、
`skills/builtin/code_wiki/scripts/__main__.py` 和
`skills/builtin/code_wiki/SKILL.md`。

## Deterministic export

`export_wiki_from_index()` 根据索引中的符号和边生成 README、架构、模块页、
图表、`index.md`、`log.md`、`SCHEMA.md` 和 `.codewiki-state.json`。

| CLI flag | API kwarg | Effect |
| --- | --- | --- |
| `--target` | `output_root` | 显式指定被索引仓库之外的输出根目录 |
| `--clean` | `clean` | 删除新导出中已不存在的模块页 |
| `--link-style` | `link_style` | `markdown` 相对链接或旧式 `wikilink` |
| `--chapter-mode` | `chapter_mode` | 输出 `modules/<name>/README.md` 而非扁平页面 |
| `--incremental` | `incremental` | 只重新生成 sources 发生变化的模块 |
| `--allow-repo-target` | `allow_repo_target` | 允许写入被索引仓库内部 |

```bash
python -m skills.builtin.code_wiki --repo-root . --target wiki/demo \
  --link-style markdown --chapter-mode --clean --incremental
```

## Module page readability

模块页现在包含 `## Overview`、`## Typical Flow` 和 `## Design Notes`。
`_module_kind_summary()` 与 `_module_call_chains()` 根据符号类别、模块出入边和
已记录调用边确定性生成这些内容。`export_wiki_from_index()` 保持确定性：
模块内没有调用边时页面会明确说明，而不是编造调用链；
`index_truncated` 会附加采样说明。hub 和调用链使用独立的全索引视图
（`_NARRATIVE_SYMBOL_CAP`），不再受导出符号上限限制；页面用 `Graph source`
明确标注这一来源。

## Link styles and chapter mode

默认的 `markdown` 样式输出相对链接；`wikilink` 保留旧式 `[[page]]` 形式。
章节模式输出 `modules/<name>/README.md`，使
`scripts/sync_wiki.py::discover_chapters` 可以直接消费导出结果。

## Verification gates

| Gate | Advisory command | Strict behaviour |
| --- | --- | --- |
| `check_wiki_verify.py` | `python scripts/checks/check_wiki_verify.py wiki` | 源文件缺失、Mermaid 符号未知、围栏不配对或残留 wikilink 时失败 |
| `check_wiki_staleness.py` | `python scripts/checks/check_wiki_staleness.py wiki` | `git diff` 标记导出源已变化时失败 |
| `check_mermaid.py` | `python scripts/checks/check_mermaid.py` | Mermaid 语法错误时失败 |

## Incremental and staleness

`--incremental` 读取上一次的 `source_sha`，用 `git diff --name-only` 计算变更路径，
只重写 `sources` 与该集合相交的模块页。入口页、图表和 `.codewiki-state.json`
始终重新生成。没有 git 历史时回退为完整重新生成。

## LLM prose contract

`SKILL.md` 的 Step 0.5 要求按 Purpose、Entry points、Mechanism、Pitfalls、Related
的顺序写散文，每个非确定性结论都带 `source:file:line` 引用，页面不超过 200 行，
并在报告完成前运行两个验证门禁。

## 降级边界

`export_wiki_from_index` 不再中止，而是分层降级：索引不可读时返回
`fallback: true` 与 `index_unreadable`，非法导出上限使用安全默认值，
`_clean_stale_modules` 记录单个删除失败并继续处理其余页面。单个模块页失败时跳过该页，
其他页照常写入；图表或入口页构建失败时写入占位页。辅助页面
（`index.md`、`log.md`、`SCHEMA.md`）和 `.codewiki-state.json` 的失败会写入 `errors`，
报告同时标记 `degraded: true`。CLI 保持结构化 JSON 输出，并在文本模式打印非致命错误数。
每一层都通过仓库统一的 Loguru logger（`from loguru import logger`）记录日志：
进入、计数与成功摘要用 `debug`，可恢复的跳过与降级用 `warning`，setup 或 CLI 硬失败用 `error`。
