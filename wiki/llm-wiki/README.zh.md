# 🧠 LLM Wiki 图层

[**English**](README.md) · **中文** · [한국어](README.ko.md) · [日本語](README.ja.md)

> `llm_wiki` 技能的设计说明：显式图层、多模态 ingest 路径与图算法查询如何与
> markdown 知识库并存，而不改变后者。

事实来源：`skills/builtin/llm_wiki/scripts/{core,ingest,search,graph,graph_query,maintenance,entities,contradictions,export}.py`、
`skills/builtin/llm_wiki/SKILL.md` 与
`config/features/infra_side/skills_tooling.py`。

## markdown 仍是唯一事实来源

wiki 仍是一组互相链接的 markdown 文件。图是**派生**的：`scripts/graph.py` 写入
`wikis/llm-wiki/.wiki_graph.db`（可丢弃、从 markdown 重建），包含四张表——
`wiki_nodes`、`wiki_edges`、`wiki_graph_meta`，以及用于可选语义召回的
`wiki_node_vectors`。默认根目录是
`APP_HOME/wikis/llm-wiki/`；路径辅助函数接受可选 `tenant`——`default` 沿用该旧根目录，
其他租户解析到 `APP_HOME/wikis/llm-wiki/<tenant>/`，并在任何读写前校验。
`init_wiki()` 会迁移旧的 `src/data/wiki/` 内容，
扫描会跳过带 `.codewiki-state.json` 的 code_wiki 树。`scripts/maintenance.py`
提供确定性的索引重建、日志轮转、完整性与过期页检查。`save_source`、`search_wiki`、
`init_wiki` 与 `lint_wiki` 保持位置参数兼容（L1），仅新增可选尾参 `tenant`；图层是附加层。

| 边的来源 | `edge_type` | confidence |
|----------|-------------|------------|
| `[[Wikilink]]` | `wikilink` | `EXTRACTED` |
| `[[Target|INFERRED]]` | `wikilink` | `INFERRED` |
| `[inline link](...)` | `inline_link` | `EXTRACTED` |
| `` `code span` `` 提及 | `mention` | `EXTRACTED` |
| frontmatter `extracted_relations` | 该关系的 `type` | 该关系的 `confidence` |

`build_wiki_graph(force=False)` 按文件 `mtime` 增量：未变化的文件跳过，变化文件的
边被替换，删除文件会移除其节点与所有相邻边。`|EXTRACTED` 可显式书写，后缀是
可选的（普通 wikilink 即 EXTRACTED）。可选的 `extracted_entities` 增加节点；
`extracted_relations` 增加带类型的边。

## 多模态 ingest

`scripts/ingest.py::save_binary_source(content_bytes, content_type, ...)` 是
`save_source`（仅文本，保持不变）旁边的附加二进制路径：

| `content_type` | 抽取器 | `raw/` 分类 |
|----------------|--------|-------------|
| `pdf` | pypdf → pdftotext → mineru | `papers` |
| `image` / `png` / `jpg` | `image_to_text`（`itt`） | `assets` |
| `audio` / `mp3` / `wav` | `speech_to_text`（`stt`） | `transcripts` |
| `video` / `mp4` / `mov` | `video_text_to_text`（`vtt`） | `transcripts` |
| `docx` | 标准库 ZIP + `word/document.xml` | `articles` |
| `xlsx` | 标准库 ZIP + sharedStrings/sheet XML | `articles` |
| `md` / `txt` | 解码 | `articles` |

一次 auxiliary-LLM 语义抽取负责 entities/relations（fail-open——provider 失败则
留下空列表），随后写入带附加 frontmatter 的 markdown 源并刷新图。缺少 `pypdf` /
`python-docx` / `openpyxl` 不会让调用失败：标准库读取器与 pdftotext/mineru 链会
退化（L5）。

`save_source` 与 `save_binary_source` 现在都会在语义抽取前按 SHA-256 去重，
并通过 `auto_maintain=True` 以 fail-open 方式追加 `log.md`、重建 `index.md`
和轮转日志。`save_search_result(url, content, query=...)` 会把网页结果写成
带 `source_url`、`research_query` 与 `source_type: web_search` frontmatter 的
普通源，再沿用同一套 ingest 维护流程。

## 图查询

`scripts/graph_query.py` 暴露读取侧：

| 函数 | 返回 |
|------|------|
| `path(a, b, max_depth=5)` | 最短无向路径 + 每跳的边类型/confidence |
| `god_nodes(limit=10, relevance_weighted=False)` | 按度数排序的节点；可选按 confidence 加权 |
| `explain(name, relevance=False)` | 邻居、方向、边类型、confidence 与来源文件 |
| `communities()` | networkx Louvain 社区；无 networkx 时为连通分量 |
| `relevance_score(a, b)` | 直接链接、来源重叠、Adamic-Adar 与类型亲和 |
| `query_graph(question, sources_only=False, semantic=False)` | token 召回 + 可选的仅源与向量召回 |

`search_wiki(keyword)` 仍是 grep 路径，适合字面字符串；涉及关系的问题推荐
`query_graph`。分词不依赖第三方库（不需要 jieba）；wiki 图刻意不与 code_intel
或 graph_rag 合并——每套图针对自己的存储与查询语言优化。

## 搜索、lint 与 CLI

`search_wiki(keyword, *, type=None, tag=None, confidence=None, limit=20)` 保留
grep 路径，但在图库可用时按度数排序命中并附带邻居。`relevance_score` 的权重
放在 `SKILLS_TOOLING["llm_wiki_relevance_weights"]`，默认排序不变。
`query_graph(..., sources_only=True)` 只保留源节点；`semantic=True` 会从
`wiki_node_vectors` 召回并通过 RRF 与 token 命中合并。两者都是 opt-in，
embed 不可用时 fail-open。`python -m skills.builtin.llm_wiki` 提供 `init`、
`ingest`、`search`、`lint`、`graph`、`index`、`log`、`contradictions detect`
与 `export`。
`lint_wiki(format="text"|"markdown")` 按严重级别分组渲染，
`scripts/checks/check_llm_wiki.py` 作为 advisory CI 门禁运行，
`--strict` 在 High 级别发现非空时失败。

## lint 图指标

`lint_wiki()` 保留原有报告，并追加一个 `graph` 块：连通性（`components`、
`largest_component`、`isolated_nodes`）、`EXTRACTED` / `INFERRED` 比例、
`low_confidence_pages`（推断边占比至少 `wiki_lint_low_confidence_ratio` 的页面）
以及 `god_nodes` 前 10。图区块是 fail-open 的：构建失败时报告
`available: false`，不会破坏原有十项检查（L7）。lint 还会校验 inline link、
tag taxonomy、crossref（`crossref_issues`）与 raw 源 provenance
（`provenance_issues`），同时保持原报告结构不变。Mermaid 语法由
`scripts/checks/check_mermaid.py` 用 `mermaid.parse()` 单独校验（无需浏览器），
`--strict` 在解析错误时失败。

## 命名空间、stub 与发布

每个 CLI 子命令都接受 `--name <wiki>` 与 `--tenant`。命名空间解析到
`APP_HOME/wikis/llm-wiki-<wiki>/`（或 `<override>/llm-wiki-<wiki>/`），
页面、图数据库与日志彼此隔离；默认根目录不变。程序化调用可用
`set_wiki_namespace()` / `reset_wiki_namespace()`。

二进制 ingest 现在会从 `extracted_entities` 幂等生成 `entities/` 页面（L11）：
frontmatter 带 `entity_type` 与引用形式的 `summary`，`_one_line()` 从抽取字段
生成 `## Summary` 和 `## Evidence` 段落，另有来源反向链接与显式的「待核实」
标记。抽取结果没有摘要或证据时，回退文本是确定性的，不调用模型；已有页面
不会被覆盖。`enrich_entity_pages()`（CLI `enrich --max-pages N`）只对自动生成
的页面调用 auxiliary LLM 扩写，跳过手改页面，模型失败时 fail-open。
`detect_contradictions()` 按 `topic` frontmatter（回退到目录）分组页面，
调用 auxiliary LLM 找出直接冲突，对称写入 `contradictions` /
`contradiction_notes` frontmatter，并且幂等；`dry_run=True` 只生成报告。

`export_wiki(target, mode="github"|"repo", clean=False, include_raw=False)`
在源 wiki 之外写入确定性快照。GitHub 模式生成 `Home.md` 与扁平化页名；
repo 模式保留路径并增加 `README.md` 章节入口，可被
`scripts/sync_wiki.py::discover_chapters` 发布。内部链接会重写为导出页名。

## 降级边界

`skills.builtin.llm_wiki.scripts` 会独立加载每个模块；某个模块损坏时只退化为 stub，
不会让整个导入失败。可选的 `numpy`、`yaml` 和 `atomic_write_text` 依赖都有本地回退：
向量召回关闭、frontmatter 使用 JSON、写入改用 `Path.write_text`。
`ingest`、`entities`、`enrich`、`graph`、`graph_query`、`search`、`maintenance`、
`export` 和 `contradictions` 都会隔离单个坏文件或坏页面，避免中断整批处理。
CLI 在命名空间非法或命令失败时返回带 `success: false` 的结构化 JSON。
每一层都通过仓库统一的 Loguru logger（`from loguru import logger`）记录日志：
进入、计数与成功摘要用 `debug`，可恢复的跳过与降级用 `warning`，setup 或 CLI 硬失败用 `error`。

## 测试

| 范围 | 测试 |
|------|------|
| 图构建、confidence 标签、增量重建 | `tests/skills/builtin/llm_wiki/test_graph_build.py` |
| path、god nodes、explain、communities、自然语言查询 | `tests/skills/builtin/llm_wiki/test_graph_query.py` |
| 二进制 ingest 与 office 读取器 | `tests/skills/builtin/llm_wiki/test_binary_ingest.py` |
| lint 图指标 | `tests/skills/builtin/llm_wiki/test_lint_graph.py` |
| 图感知搜索与 CLI | `tests/skills/builtin/llm_wiki/test_search.py`、`tests/skills/builtin/llm_wiki/test_cli.py` |
| relevance、仅源与语义召回 | `tests/skills/builtin/llm_wiki/test_graph_query.py`、`tests/skills/builtin/llm_wiki/test_embedding_recall.py` |
| advisory lint 门禁 | `tests/scripts/test_check_llm_wiki.py` |
| 命名空间与实体 stub | `tests/skills/builtin/llm_wiki/test_namespace_stubs.py` |
| 矛盾检测 | `tests/skills/builtin/llm_wiki/test_contradictions.py` |
| wiki 导出 | `tests/skills/builtin/llm_wiki/test_export.py` |
| 分层降级 | `tests/skills/builtin/llm_wiki/test_degradation.py` |
