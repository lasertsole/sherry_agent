# GraphRAG 路径查询

`multimodal_rag` 技能的 LightRAG 引擎按向量相似度召回实体与关系，再把多跳拼接
留给 LLM。本页记录在该召回之上新增的显式路径层、随之落地的召回阈值调优，以及
关于稀疏召回的调研结论（附改动前后的实测数据）。

## 租户级存储

`LightRAG` 与 `RAGAnything` 通过 `runtime/session/tenant.py` 解析工作目录：`default`
沿用 `SRC_DIR/rag/store`，其他租户使用 `SRC_DIR/rag/<tenant>/store` 以及租户内的
`output/` 目录。租户来自 fleet cell 的 `SHERRY_TENANT`，作为 `StateKey.TENANT_ID`
绑定到会话，并在构造任何路径前校验；`query`、`folder_index` 和 `file_index` 也接受
显式 `tenant` 参数，供共享进程调用方使用。没有 CLI `--tenant` 开关——技能示例直接
调用 `asyncio.run(...)`。

## 缺口

`graph_rag` 的 LightRAG 没有任何路径算法：`query_nodes_by_vector` 与关系召回各自做
一次向量搜索（默认 `top_k=40`）后直接返回。中间桥接实体一旦落在 top-k 之外，
即使图里确实存在这条链路，"A 和 B 什么关系"也无法通过遍历回答——所谓"多跳"
只是 LLM 在候选集合上做推理的概率事件。

实体向量是纯稠密的（`BGE-M3`，1024 维）。包内引擎里没有稀疏通道，也没有
BM25 兜底。

## 路径层

`skills/builtin/core/multimodal_rag/scripts/graph_rag/path_search.py` 属于技能层
（LightRAG 侧只在 `operate.py` 增加一个分发钩子）：

- **端点解析**——按成本从低到高三遍：图节点精确名 → 图标签包含匹配
  （`Kepler-7 launch pad` → `Kepler-7 Launch Pad`）→ 以
  `compute_mdhash_id(..., prefix="ent-")` 为键的实体向量召回。
- **BFS**——枚举解析出的端点之间的全部简单路径，最多 `max_depth=3` 跳，按
  `(hops, -average edge weight)` 排序并截断到 `top_k_paths=10`。路径内不重复节点；全局
  `max_visit_nodes` 预算与每层 `max_frontier` 上限约束稠密图的开销。
- **Beam 兜底**——仅在 BFS 一无所获时运行：双向、embedding 引导的 beam
  （`beam_width=5`、`beam_max_hops=5`），按"到对侧端点的余弦相似度 +
  `0.2 × edge weight`"给邻居打分，在第一个相遇节点停止。向量来自
  `SNKVVectorStorage.get_vectors_by_ids`。
- **格式化**——LLM 提示词拿到显式链路，外加每个节点、每条边的描述与所经边的
  源 chunk；结构化载荷（`entities` / `relationships` / `chunks` /
  `references`）合并进正常召回数据，并附带 `path_info` 元数据块。

两个入口会用到它：

- `mode="path"` 只跑路径搜索；找不到路径时退回 `hybrid` 召回，因此该模式不会
  用空上下文作答。
- 读起来像关系型问题的 `mix` / `hybrid` 查询（中、英、日、韩四语模式；
  `is_relationship_query`）会自动把路径段合并进上下文。

所有数值都放在
`config/features/agent_side/graph_rag_path.py::GRAPH_RAG_PATH`。

## 召回阈值

LightRAG 的默认值几乎放行一切：`TOP_K=40`、`CHUNK_TOP_K=20`、
`COSINE_THRESHOLD=0.2`，且 `MIN_RERANK_SCORE` 关闭。调优后的默认值是
`TOP_K=20`、`CHUNK_TOP_K=12`、`COSINE_THRESHOLD=0.4` 与
`MIN_RERANK_SCORE=0.5`，外加图规模上限
`MAX_SOURCE_IDS_PER_ENTITY=50`、`MAX_SOURCE_IDS_PER_RELATION=50`、
`SOURCE_IDS_LIMIT_METHOD=FIFO` 和 `RELATED_CHUNK_NUMBER=5`。

这些变量在 `graph_rag/__init__.py` 里、**先于** vendored 包导入时设置：
`QueryParam` 与 LightRAG dataclass 会在导入时把环境变量读成类级默认值，旧位置
（`base.py` 里自己的 LightRAG 导入之后）实际上从未生效。

## FTS5 实体混合检索

`entities_vdb` 现在有可选的 SQLite FTS5 影子索引
（`graph_rag/fts_shadow_index.py`）。`_strip_bom`、函数名、文件名这类短标识符
是精确匹配问题，因此 FTS5 关键词召回会与原有向量余弦分数合并。
`relationships_vdb` 和 `chunks_vdb` 刻意保持纯向量：散文描述更适合语义相似。

索引把 `entity_name`、`content`、`keywords` 镜像到两张 FTS5 表
（`unicode61` 用于 ASCII 标识符，`trigram` 用于中文/子串查询），并在
`SNKVVectorStorage.upsert()` / `delete()` 内同步。检索默认关闭，由
`GRAPH_RAG_PATH["fts_hybrid_enabled"]` 开启；权重为
`fts_hybrid_weight=0.4`、`fts_hybrid_vec_weight=0.6`。FTS 无命中时退化为原
向量排序。合并结果保留向量侧元数据（`entity_name`、`content`、
`source_id`），供下游 `_get_node_data` 使用。

同时完成了两项清理：

- `QueryParam.mode` 不再接受 `bypass`（未知 mode 现在会在运行时报错），
  `lightrag.py` 中的相关分发分支已删除。
- 原 `vendored_lightrag/`、`vendored_raganything/` 已合并进 `graph_rag/`：
  LightRAG 位于包根目录（基类在 `lightrag_base.py`，Sherry 适配在
  `sherry_adapter.py`），RAG-Anything 位于 `raganything/`。裸导入名
  `lightrag` / `raganything` 仍通过 `sys.modules` 别名指向包内副本。

## 稀疏召回：为什么没有实现

计划的稀疏通道被 embedding 层挡住。
`models/embed_model/text/core.py::CustomEmbedding` 只产出一个稠密向量——本地走
llama.cpp `create_embedding`，远程走 OpenAI 兼容的 `/embeddings` 端点。
`SNKVVectorStorage` 只有单路 HNSW 余弦索引，`EmbeddingFunc` 只返回一个
`ndarray`。要用 BGE-M3 原生稀疏输出，需要 `FlagEmbedding`（PyTorch 加几百
MiB）或一个支持稀疏的端点；两者都不适合桌面打包。稀有 ID/版本串的召回已由上文的 FTS5 影子索引覆盖；原生双路稀疏索引仍不在范围内。

本地/远程的选择是构造期 Strategy：`build_embed_model` 注入
`_LocalEmbeddingBackend` 或 `_RemoteEmbeddingBackend`，门面只做委托
（2026-11-09 审计 M2）。重排器使用同一形态（`models/reranker_model` 里的
`_LocalGgufBackend` / `_CloudBackend`，审计 H5）。

## 可选 embedding 与降级

`build_embed_model` 仍保持严格语义。`try_build_embed_model()` 对其包装：远程配置缺失或后端不可用时返回 `None`，并把原因记录到 `last_embed_error()`。降级由消费方决定：RAG 适配在打开存储前用 `EmbeddingUnavailableError` 快速失败；context-engine 消息 / 记忆索引跳过语义路径，FTS 召回继续可用；RAG eval 去掉 `AnswerRelevancy` / `ContextPrecision`，并在报告中写入 `embedding_available` 与 `skipped_metrics`。配置确定的调用方仍走原严格工厂。

覆盖：`tests/models/test_embed_model.py`、`tests/models/test_embed_degradation.py`、`evals/graph_rag/metric_policy.py`。

## 可选检索与来源增强

所有 GraphRAG 增强项都通过 `config/features/agent_side/graph_rag_path.py` 中的
`GRAPH_RAG_PATH` **按需开启**；每个开关都默认为原有行为，除非显式打开，否则索引与查询不变。

| 配置键 | 默认值 | 开启后的效果 |
| :----- | :----- | :----------- |
| `path_score_threshold` / `flow_weight_alpha` / `flow_weight_beta` | `0.0` / `0.8` / `0.0` | G1：路径绝对剪枝与 1/degree 流权打分（默认保留最短路排序）。 |
| `candidate_multiplier` | `1.0` | F1：rerank 前按 `top_k × multiplier` 多召回，再截回 `chunk_top_k`。 |
| `retrieval_granularity` | `"chunk"` | G3：`"auto"` 优先实体摘要上下文，回落 chunk。 |
| `entity_type_normalization` | `False` | G5：实体类型归一为 canonical 名（`company`/`person`/`product`/`location`）；FTS 与向量从不读该字段。 |
| `relation_temporal_filter` | `False` | Phase 3：非 history 查询隐藏标记了 `invalid_at` 的边。 |
| `episode_provenance` / `entity_resolution` | `False` | Episode 节点 + `MENTIONED_IN` 边，以及三级（精确/模糊/LLM）实体去重。 |
| `rag_retrieval_provenance` | `False` | F4：发出带召回来源 id 的 `rag_retrieval` trajectory 事件。 |

始终启用但无副作用的新增：`relation_type` 在抽取时归入 `RELATION_SCHEMA`，而 `keywords` 保持原样（FTS/向量检索不受影响）；chunk sidecar 可携带 `page_numbers`/`captions`/`summary_keyphrases`；`validate_embedding_vector()` 在 HNSW 入库前拒绝非有限、零向量或维度不符的向量。doc-status 存储提供 `integrity_digest()` 与保留期 `expires_at`/`get_expired_docs()`；`transitive.py` 与 `temporal.py` 为按需调用方提供基于 schema 的传递展开与双时态工具。覆盖测试：`tests/skills/builtin/core/multimodal_rag/test_rag_enhancements.py`。

## 实测效果

`evals/graph_rag/multihop_bench.py` 索引一个带近似名干扰项的 20 文档语料
（102 个节点 / 106 条边），考察 6 个问题：4 个最短链路为 2-5 跳的关系问题，
外加 2 个单跳对照问题。两次运行查询的是**同一个**索引。

| 指标（多跳问题） | 改前 `mix` | 改后 `mix` | 改后 `mode="path"` |
| :--------------- | :--------- | :--------- | :----------------- |
| 上下文桥接召回   | 1.000      | 1.000      | 1.000              |
| 回答桥接召回     | 0.875      | 1.000      | 1.000              |
| 回答包含全部桥接 | 0.750      | 1.000      | 1.000              |
| 上下文总字符数   | 155,720    | 87,351     | 23,834             |
| 单跳对照准确率   | 1.000      | 1.000      | 1.000              |

上下文体积在 `mix` 下下降 `44%`、在 `mode="path"` 下下降 `85%`，同时回答桥接
召回从 `0.875` 升到 `1.000`。同一张图上的路径延迟为每次查询 `2-13 ms`
（BFS `2-5 ms`，beam `11-13 ms`），远低于 BFS `500 ms`、beam `2 s` 的目标。
beam 找到了 3 跳 BFS 找不到的 4、5 跳链路，因此它作为兜底默认开启。

单跳 RAGAS 套件（`evals/results/graph_rag/20261019_233415`）的 faithfulness、
context recall 与 context precision 保持 `1.000`；answer relevancy 为 `0.916`，
两次改前运行分别是 `0.963` 与 `0.934`——落在运行间波动范围内，正确性指标不变。

结论：优于改动前的流水线，两份 GraphRAG 计划文档已删除。

## 测试

```bash
uv run --no-sync pytest tests/skills/builtin/core/multimodal_rag/test_path_search.py \
  tests/skills/builtin/core/multimodal_rag/test_path_query_integration.py \
  tests/skills/builtin/core/multimodal_rag/test_fts_hybrid.py -q
uv run --no-sync python evals/graph_rag/multihop_bench.py --modes mix,path
uv run --group evals python evals/evals.py graph_rag
```

单元测试固定了跳数保证、防环、路径上限、标签与向量端点解析以及 beam 兜底；
集成测试在真实 SNKV 存储上、不调用 LLM 地跑 `mode="path"` 与 `mix` 自动合并。
RAGAS 套件仍是单跳回答质量的回归门。
