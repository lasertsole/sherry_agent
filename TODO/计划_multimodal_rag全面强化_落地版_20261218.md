# 落地计划：multimodal_rag 全面强化 + Episode 架构升级（合并版）

- 日期：2026-12-18
- 合并自：`计划_multimodal_rag全面强化_合并版`（F1-F7+G1-G4）+ `计划_graphiti_episode_before_after`（Phase 1-4）
- 原则：每个改动给 BEFORE（旧代码+文件:行）+ AFTER（新代码），自包含，不引用外部项目源码
- 执行顺序：P0 → P1 → P2 → P3 → P4

---

## P0-1：G1 path threshold 剪枝 + flow 权重归一化

文件：`skills/builtin/core/multimodal_rag/scripts/graph_rag/path_search.py`

### BEFORE（:411 `_score_paths`，当前无 threshold，score=hop 数）：
```python
def _score_paths(
    paths: list[tuple[str, ...]],
    weights: dict[tuple[str, str], float],
    source: str,
) -> list[GraphPath]:
    scored: list[GraphPath] = []
    for nodes in paths:
        edges = tuple(zip(nodes, nodes[1:]))
        edge_weights = [weights.get((a, b), weights.get((b, a), 1.0)) for a, b in edges]
        avg_weight = sum(edge_weights) / len(edge_weights) if edge_weights else 1.0
        scored.append(
            GraphPath(nodes=nodes, edges=edges, avg_weight=avg_weight,
                      score=float(len(edges)), source=source)
        )
    scored.sort(key=lambda path: (path.score, -path.avg_weight))
    return scored
```

### AFTER（加 threshold 绝对剪枝 + flow weight 1/degree 归一化）：
```python
def _score_paths(
    paths: list[tuple[str, ...]],
    weights: dict[tuple[str, str], float],
    source: str,
    *,
    degree_map: dict[str, int] | None = None,
    threshold: float = 0.0,
    flow_alpha: float = 0.8,
    flow_beta: float = 0.2,
) -> list[GraphPath]:
    scored: list[GraphPath] = []
    for nodes in paths:
        edges = tuple(zip(nodes, nodes[1:]))
        edge_weights = [weights.get((a, b), weights.get((b, a), 1.0)) for a, b in edges]
        avg_weight = sum(edge_weights) / len(edge_weights) if edge_weights else 1.0
        # flow weight: 1/degree(dst) 归一化（高度数节点边权稀释，桥接边放大）
        if degree_map:
            flow_weights = []
            for a, b in edges:
                deg = degree_map.get(b, 1)
                flow_weights.append(avg_weight / max(deg, 1))
            flow_score = sum(flow_weights) / len(flow_weights) if flow_weights else 0.0
        else:
            flow_score = avg_weight
        final_score = flow_alpha * avg_weight + flow_beta * flow_score
        if threshold > 0 and final_score < threshold:
            continue  # 绝对剪枝：低于阈值的路径丢弃
        scored.append(
            GraphPath(nodes=nodes, edges=edges, avg_weight=avg_weight,
                      score=final_score, source=source)
        )
    scored.sort(key=lambda path: (-path.score, len(path.edges)))
    return scored
```

### BEFORE（:120 `_edge_weights`，返回原始 weight）：
```python
async def _edge_weights(graph, pairs):
    # ... 返回 {pair: float(data.get("weight", 1.0))}
```

### AFTER（加 degree_map 计算供 flow weight 用，不改 `_edge_weights` 返回类型）：
```python
# _edge_weights 不改——保持返回 dict（beam search 也调它，改返回类型会崩）
# 新增独立的 _compute_node_degrees 供 flow weight 用
async def _compute_node_degrees(graph, pairs) -> dict[str, int]:
    """计算节点度数（供 flow weight 1/degree 归一化用）。"""
    degrees: dict[str, int] = {}
    for a, b in pairs:
        degrees[a] = degrees.get(a, 0) + 1
        degrees[b] = degrees.get(b, 0) + 1
    return degrees
```

### 调用点改（`search_paths` 内调 `_score_paths` 处）：
**BEFORE**：
```python
weights = await _edge_weights(graph, ...)
scored = _score_paths(paths, weights, source)
```
**AFTER**：
```python
weights = await _edge_weights(graph, ...)          # 不变，仍返回 dict
degree_map = await _compute_node_degrees(graph, ...)  # 新增，独立调
scored = _score_paths(
    paths, weights, source,
    degree_map=degree_map,
    threshold=GRAPH_RAG_PATH.get("path_score_threshold", 0.0),
    flow_alpha=GRAPH_RAG_PATH.get("flow_weight_alpha", 0.8),
    flow_beta=GRAPH_RAG_PATH.get("flow_weight_beta", 0.2),
)
```

### config 加字段

文件：`config/features/agent_side/graph_rag_path.py`

**BEFORE**（GRAPH_RAG_PATH dict 末尾）：
```python
    "fts_hybrid_vec_weight": 0.6,
}
```

**AFTER**：
```python
    "fts_hybrid_weight": 0.4,
    "fts_hybrid_vec_weight": 0.6,
    "path_score_threshold": 0.1,   # G1: 低于此分的路径绝对丢弃
    "flow_weight_alpha": 0.8,      # G1: avg_weight 权重
    "flow_weight_beta": 0.2,       # G1: flow_weight 权重
    # G4 的 transitive/aliases 统一到 RELATION_SCHEMA（见 P2-3 G4-a），不再在此处放正则
}
```

---

## P0-2：F2+G3 chunk sidecar 补字段 + 多粒度检索

### F2 parser 已输出字段（无需改 parser，确认 chunker 传播即可）

文件：`skills/builtin/core/multimodal_rag/scripts/graph_rag/raganything/parser.py:1829`

parser 已在 block dict 输出 `page_idx`/`image_caption`/`table_caption`：
```python
# parser.py:1829（现状，不改）
return {
    "type": "image",
    "img_path": str(image_path.resolve()),
    "image_caption": block.get("caption", ""),
    "page_idx": cnt // 10,  # ← 已有
}
# parser.py:1849 table 同理
return {
    "type": "table",
    "table_caption": block.get("caption", ""),
    "page_idx": cnt // 10,  # ← 已有
}
```

**需确认**：chunker 把 block 的 `page_idx`/`caption` 传播到 chunk 的 `dp`（或 `dp["sidecar"]`）。normalize_chunk_sidecar 的 AFTER 代码已 fallback 读 `dp.get("page_idx")`——如果 chunker 没传播，加一行 chunker 改动把 block 的 page_idx/caption 写进 chunk sidecar。

文件：`skills/builtin/core/multimodal_rag/scripts/graph_rag/chunk_schema.py:200`

**BEFORE**（`normalize_chunk_sidecar` 返回 type/id/refs）：
```python
def normalize_chunk_sidecar(dp: dict[str, Any]) -> dict[str, Any] | None:
    sidecar = dp.get("sidecar")
    if not isinstance(sidecar, dict):
        return None
    sidecar_type = str(sidecar.get("type") or "").strip()
    sidecar_id = str(sidecar.get("id") or "").strip()
    if sidecar_type not in _SIDECAR_TYPES or not sidecar_id:
        return None
    refs_raw = sidecar.get("refs")
    # ... 返回 {"type": ..., "id": ..., "refs": [...]}
```

**AFTER**（加 page_numbers/captions/summary_keyphrases）：
```python
def normalize_chunk_sidecar(dp: dict[str, Any]) -> dict[str, Any] | None:
    sidecar = dp.get("sidecar")
    if not isinstance(sidecar, dict):
        return None
    sidecar_type = str(sidecar.get("type") or "").strip()
    sidecar_id = str(sidecar.get("id") or "").strip()
    if sidecar_type not in _SIDECAR_TYPES or not sidecar_id:
        return None
    refs_raw = sidecar.get("refs")
    # ... refs 处理不变 ...
    result = {"type": sidecar_type, "id": sidecar_id, "refs": refs}
    # F2: 从 dp 或 sidecar 补 page_numbers / captions
    page_idx = dp.get("page_idx") or sidecar.get("page_idx")
    if page_idx is not None:
        result["page_numbers"] = [int(page_idx)] if isinstance(page_idx, (int, float)) else []
    captions_raw = sidecar.get("captions") or []
    if isinstance(captions_raw, list):
        result["captions"] = [str(c) for c in captions_raw if c]
    # G3: summary_keyphrases（从已有 entity 描述抽，索引时填）
    keyphrases = sidecar.get("summary_keyphrases")
    if isinstance(keyphrases, list):
        result["summary_keyphrases"] = [str(k) for k in keyphrases if k]
    return result
```

### G3 多粒度检索

文件：`skills/builtin/core/multimodal_rag/scripts/graph_rag/lightrag.py:189`

**BEFORE**（QueryParam 无 granularity/multiplier）：
```python
    top_k: int = field(default=get_env_value("TOP_K", DEFAULT_TOP_K, int))
    chunk_top_k: int = field(default=get_env_value("CHUNK_TOP_K", DEFAULT_CHUNK_TOP_K, int))
```

**AFTER**（加 candidate_multiplier + retrieval_granularity）：
```python
    top_k: int = field(default=get_env_value("TOP_K", DEFAULT_TOP_K, int))
    chunk_top_k: int = field(default=get_env_value("CHUNK_TOP_K", DEFAULT_CHUNK_TOP_K, int))
    # F1: over-fetch 倍数（rerank 后截 top_k；enable_rerank=False 时不生效）
    candidate_multiplier: float = field(default=get_env_value("CANDIDATE_MULTIPLIER", 1.0, float))
    # G3: 检索粒度（auto=先 entity summary 再 chunk fallback）
    retrieval_granularity: str = field(default="auto")
```

### G3 检索路径（`operate.py` `_get_vector_context` + `kg_query`）

**BEFORE**（chunk 召回固定 top_k）：
```python
vector_chunks = await _get_vector_context(query, query_param, ...)
# 返回 chunk 级结果（768 token/chunk）
```

**AFTER**（两级：entity summary 优先 + chunk fallback）：
```python
# G3: 两级检索
effective_top_k = int(query_param.chunk_top_k * query_param.candidate_multiplier) \
    if query_param.enable_rerank else query_param.chunk_top_k

if query_param.retrieval_granularity in ("auto", "entity"):
    # 先查 entity-level summary（~50 token/条）
    summary_chunks = await _get_entity_summary_context(query, effective_top_k, ...)
    if summary_chunks and len(summary_chunks) >= 3:
        vector_chunks = summary_chunks
    else:
        vector_chunks = await _get_vector_context(query, query_param, ...)  # fallback chunk
else:
    vector_chunks = await _get_vector_context(query, query_param, ...)

# rerank 后截 chunk_top_k
if query_param.enable_rerank and len(vector_chunks) > query_param.chunk_top_k:
    vector_chunks = vector_chunks[:query_param.chunk_top_k]
```

---

## P1-1：F6 embedding 入库校验

文件：`skills/builtin/core/multimodal_rag/scripts/graph_rag/kg/snkv_vector_impl.py:360`

**BEFORE**（upsert 直接 add，无校验）：
```python
            ids_arr = np.array(list(new_ids.values()), dtype=np.uint64)
            vecs_arr = np.stack([emb.astype(np.float32) for emb in embeddings])
            # ... 直接 self._index.add(ids_arr, vecs_arr)
```

**AFTER**（加 validate_embedding_vector 校验）：
```python
            # F6: 校验向量（finite/dims/非零）
            valid_ids = []
            valid_vecs = []
            for emb, id_val in zip(embeddings, new_ids.values()):
                vec = emb.astype(np.float32)
                if not np.all(np.isfinite(vec)):
                    logger.warning(f"embedding validation: non-finite values, skipping id={id_val}")
                    continue
                if np.all(vec == 0):
                    logger.warning(f"embedding validation: zero vector, skipping id={id_val}")
                    continue
                if self._dims and len(vec) != self._dims:
                    logger.warning(f"embedding validation: dim mismatch {len(vec)}!={self._dims}, skipping id={id_val}")
                    continue
                valid_ids.append(id_val)
                valid_vecs.append(vec)
            if not valid_ids:
                return
            ids_arr = np.array(valid_ids, dtype=np.uint64)
            vecs_arr = np.stack(valid_vecs)
```

---

## P1-2：Episode Phase 1（已实现 ✅）

见 `TODO/计划_graphiti_episode_before_after_20261218.md` Phase 1 段（完整代码已写）。
文件：`graph_rag/episode.py`（新）、`rag_index.py`（改）、`test_episode.py`（新，10 passed）。

---

## P1-3：Phase 2 entity 解析升级（替换 merge-by-name）

文件：`skills/builtin/core/multimodal_rag/scripts/graph_rag/operate.py:1937`

### BEFORE（`_merge_nodes_then_upsert` 按名匹配 + LLM 折叠描述）：
```python
async def _merge_nodes_then_upsert(
    entity_name, nodes_data, knowledge_graph_inst, entity_vdb, global_config, ...
):
    # 1. get_node(entity_name) — 按 name 取已存在
    # 2. merge source_id lists, entity_type by majority
    # 3. combine descriptions → _handle_entity_relation_summary (LLM 折叠)
    # 4. upsert_node merged data
```

### AFTER（`_resolve_entities_then_upsert` 三级 cascade + 非破坏性）：
```python
async def _resolve_entities_then_upsert(
    entity_name: str,
    nodes_data: list[dict],
    knowledge_graph_inst: BaseGraphStorage,
    entity_vdb: BaseVectorStorage | None,
    global_config: dict,
    ...,
    episode_id: str | None = None,  # Phase 2: episode provenance
) -> dict[str, str]:
    """三级 entity 解析：精确名 → MinHash/LSH → LLM dedupe。返回 uuid_map。"""
    uuid_map: dict[str, str] = {}
    for node_data in nodes_data:
        name = node_data.get("entity_name", entity_name)
        normalized = name.strip().lower()

        # Tier 1: 精确名匹配
        existing = await knowledge_graph_inst.get_node(name)
        if existing:
            merged = _merge_non_empty_attributes(existing, node_data)
            merged["source_id"] = _merge_source_ids(existing.get("source_id", ""), node_data.get("source_id", ""))
            await knowledge_graph_inst.upsert_node(name, merged)
            uuid_map[name] = name
            continue

        # Tier 2: MinHash/LSH fuzzy（3-gram shingle, Jaccard ≥ 0.9）
        candidates = await _fuzzy_match_entities(entity_vdb, name, top_k=5)
        best_match = None
        for cand in candidates:
            jaccard = _jaccard_similarity(_shingles(normalized), _shingles(cand.lower()))
            if jaccard >= 0.9:
                best_match = cand
                break
        if best_match:
            existing = await knowledge_graph_inst.get_node(best_match)
            merged = _merge_non_empty_attributes(existing, node_data)
            await knowledge_graph_inst.upsert_node(best_match, merged)
            uuid_map[name] = best_match
            continue

        # Tier 3: LLM dedupe（候选 + context）
        if candidates:
            dup_id = await _llm_dedupe_node(name, candidates, node_data, global_config)
            if dup_id and dup_id != "-1":
                existing = await knowledge_graph_inst.get_node(dup_id)
                merged = _merge_non_empty_attributes(existing, node_data)
                await knowledge_graph_inst.upsert_node(dup_id, merged)
                uuid_map[name] = dup_id
                continue

        # 新实体：直接 upsert（不调 _handle_entity_relation_summary 折叠）
        await knowledge_graph_inst.upsert_node(name, node_data)
        uuid_map[name] = name

        # Phase 2: MENTIONED_IN edge（episode → entity）
        if episode_id:
            await knowledge_graph_inst.upsert_edge(
                episode_id, name, {"edge_type": "mentioned_in", "created_at": _now_iso()}
            )

    return uuid_map
```

### 新增工具函数（`graph_rag/entity_resolution.py`）：
```python
def _merge_non_empty_attributes(existing: dict, new: dict) -> dict:
    """Overlay: new non-empty values win; never let null/empty erase existing."""
    merged = dict(existing)
    for k, v in new.items():
        if v is not None and v != "" and v != []:
            merged[k] = v
    return merged

def _shingles(text: str, k: int = 3) -> set[str]:
    """3-gram character shingles for MinHash/LSH."""
    return {text[i:i+k] for i in range(len(text) - k + 1)} if len(text) >= k else {text}

def _jaccard_similarity(a: set[str], b: set[str]) -> float:
    if not a and not b:
        return 0.0
    return len(a & b) / len(a | b)
```

### 调用点（`operate.py` pipeline 调 `_merge_nodes_then_upsert` 处）：
**BEFORE**：
```python
await _merge_nodes_then_upsert(entity_name, nodes_data, ...)
```
**AFTER**：
```python
uuid_map = await _resolve_entities_then_upsert(entity_name, nodes_data, ..., episode_id=current_episode_id)
# 重映射边端点
for edge in edges_data:
    edge["src_id"] = uuid_map.get(edge["src_id"], edge["src_id"])
    edge["tgt_id"] = uuid_map.get(edge["tgt_id"], edge["tgt_id"])
```

---

## P2-1：Phase 3 edge 双时态 + 矛盾检测

文件：`skills/builtin/core/multimodal_rag/scripts/graph_rag/operate.py:2249`

### BEFORE（`_merge_edges_then_upsert` 合并 + LLM 折叠）：
```python
async def _merge_edges_then_upsert(
    src_id, tgt_id, edges_data, knowledge_graph_inst, ...
):
    # 1. get_edge(src, tgt) — 按 canonical key 取
    # 2. merge weight/source_ids/keywords/descriptions
    # 3. re-summarize if token budget exceeded
    # 4. upsert_edge merged data
```

### AFTER（`_resolve_edges_then_upsert` dedupe + contradiction + temporal）：
```python
async def _resolve_edges_then_upsert(
    src_id: str, tgt_id: str, edges_data: list[dict],
    knowledge_graph_inst, ..., episode_id: str | None = None,
) -> None:
    for edge_data in edges_data:
        # 候选：同 (src,dst) pair 的已有边
        existing_edges = await _get_edges_between(knowledge_graph_inst, src_id, tgt_id)

        # 快速路径：精确重复（同 fact 文本 + endpoints）
        for existing in existing_edges:
            if _normalize_fact(existing.get("description", "")) == _normalize_fact(edge_data.get("description", "")):
                # 追加 episode provenance（不新建边）
                episodes = existing.get("episodes", "").split(",") if existing.get("episodes") else []
                if episode_id and episode_id not in episodes:
                    episodes.append(episode_id)
                existing["episodes"] = ",".join(episodes)
                await knowledge_graph_inst.upsert_edge(src_id, tgt_id, existing)
                break
        else:
            # LLM 判定：duplicate / contradicted / new
            decision = await _llm_dedupe_edges(edge_data, existing_edges, global_config)
            now_iso = datetime.now(UTC).isoformat(timespec="seconds")

            # 矛盾失效
            for contradicted_id in decision.get("contradicted", []):
                old = existing_edges[contradicted_id]
                if _intervals_overlap(edge_data, old):
                    old["invalid_at"] = edge_data.get("valid_at", now_iso)
                    old["expired_at"] = now_iso
                    await knowledge_graph_inst.upsert_edge(src_id, tgt_id, old)

            # 新边：加时态字段 + provenance + relation_type
            edge_data["valid_at"] = edge_data.get("valid_at", now_iso)
            edge_data["invalid_at"] = None
            edge_data["expired_at"] = None
            edge_data["episodes"] = episode_id or ""
            # G4: relation_type 已在抽取时设好（classify_relation_type）；旧边无此字段 → "other"
            edge_data.setdefault("relation_type", "other")
            await knowledge_graph_inst.upsert_edge(src_id, tgt_id, edge_data)
```

---

## P2-2：Phase 3/4 查询时态过滤

文件：`skills/builtin/core/multimodal_rag/scripts/graph_rag/operate.py:4370+`（kg_query 边召回处）

**BEFORE**（返回所有边）：
```python
# 获取边后直接用
relations_context = await _get_edge_data(...)
```

**AFTER**（默认过滤 invalid_at IS NULL）：
```python
relations_context = await _get_edge_data(...)
# Phase 3/4: 时态过滤（旧边无 invalid_at 字段 → None → 通过）
if query_param.mode != "history":
    relations_context = [
        r for r in relations_context
        if r.get("invalid_at") is None
    ]
```

---

## P2-3：G4 传递闭包（统一 RelationSchema + 三层跨语种归一化 + BFS 展开）

### G4-a 统一 RelationSchema（三散件合一）

文件：`config/features/agent_side/graph_rag_path.py`

**BEFORE**（散件：transitive 正则 + 别名表 + 归一化函数，三处分散）：
```python
# 散件 1: 正则
"transitive_relation_types": (r"subsidiary_of", r"part_of", ...)
# 散件 2: 别名表
RELATION_TYPE_ALIASES = {"subsidiary_of": ("is_subsidiary_of", "子公司", ...)}
# 散件 3: 归一化函数
def normalize_relation_type(rel_type): ...
```

**AFTER**（统一 RELATION_SCHEMA：transitive/aliases/inverse 一个 dict 管）：
```python
# G4: 统一关系 schema——确定性关系的单一事实源
# 只管有特殊属性的关系（transitive/symmetric/inverse）；
# 不在 schema 里的关系 = 自由文本，不归一化，不触发特殊行为
RELATION_SCHEMA: dict[str, dict] = {
    "subsidiary_of": {
        "transitive": True,
        "aliases": ("is_subsidiary_of", "subsidiary", "wholly_owned",
                     "子公司", "附属公司", "子企業"),
        "inverse": "has_subsidiary",
    },
    "part_of": {
        "transitive": True,
        "aliases": ("belongs_to", "component_of", "is_part_of", "contains",
                     "组成部分", "属于", "包含于"),
        "inverse": "contains",
    },
    "depends_on": {
        "transitive": True,
        "aliases": ("depends", "requires", "dependency", "import",
                     "依赖", "需要", "引用"),
    },
    "located_in": {
        "transitive": True,
        "aliases": ("in", "situated_in", "based_in", "headquartered_in",
                     "位于", "在", "总部位于"),
    },
    "owned_by": {
        "transitive": True,
        "aliases": ("acquired_by", "parent_company",
                     "被收购", "隶属", "母公司"),
        "inverse": "owns",
    },
    # 自由文本关系（founded_by / announced / competes_with 等）不在此处
    # → 保留原名，不归一化，不触发传递/对称等行为
}


def classify_relation_type(rel_type: str) -> str:
    """分类关系类型：匹配 schema → canonical 名；未匹配 → "other"。

    返回值写入 edge 的 ``relation_type`` 字段（不影响 ``keywords``）。
    ``keywords`` 保持原始自由文本（FTS/向量/搜索 照常用）。
    """
    if not rel_type:
        return "other"
    normalized = rel_type.strip().lower().replace(" ", "_").replace("-", "_")
    for canonical, props in RELATION_SCHEMA.items():
        if normalized == canonical:
            return canonical
        if normalized in props.get("aliases", ()):
            return canonical
    return "other"  # 未匹配 → "other"（keywords 保留原始名，不需要 relation_detail）


def is_transitive_relation(rel_type: str) -> bool:
    """查 schema 的 transitive 字段——不再用正则子串匹配。"""
    return RELATION_SCHEMA.get(rel_type, {}).get("transitive", False)


def is_canonical_relation(rel_type: str) -> bool:
    """是否是 schema 里的确定性关系（非 "other"）。"""
    return rel_type in RELATION_SCHEMA


# config GRAPH_RAG_PATH 末尾不再需要 transitive_relation_types 正则
# 传递判定改为 is_transitive_relation() 查 relation_type 字段
```

### G4-b 抽取后分类（operate.py，sync 函数加 relation_type，不动 keywords）

`_handle_single_relationship_extraction`（:577）是**同步函数**——不能加 `await`。

**关键设计**：**`keywords` 不动**（保持自由文本给 FTS/向量/搜索），新增 `relation_type` 字段做 schema 分类。

**BEFORE**（edge_keywords 自由文本直接返回，无 relation_type）：
```python
def _handle_single_relationship_extraction(record_attributes, chunk_key, ...):
    # ...
    edge_keywords = sanitize_and_normalize_extracted_text(
        record_attributes[3], remove_inner_quotes=True
    )
    edge_keywords = edge_keywords.replace("，", ",")
    # ...
    return dict(
        # ...
        keywords=edge_keywords,   # ← 自由文本（FTS/向量/搜索用）
    )
```

**AFTER（keywords 不动 + 新增 relation_type 字段，sync，不加 await）**：
```python
def _handle_single_relationship_extraction(record_attributes, chunk_key, ...):
    # ...
    edge_keywords = sanitize_and_normalize_extracted_text(
        record_attributes[3], remove_inner_quotes=True
    )
    edge_keywords = edge_keywords.replace("，", ",")

    # G4 层 2: keywords 不动；新增 relation_type 做 schema 分类
    from config.features.agent_side.graph_rag_path import classify_relation_type
    relation_type = classify_relation_type(edge_keywords)  # "subsidiary_of" 或 "other"

    # ...
    return dict(
        src_id=source,
        tgt_id=target,
        weight=weight,
        description=edge_description,
        keywords=edge_keywords,       # ← 不动，保持自由文本（FTS/向量/搜索 照常用）
        relation_type=relation_type, # ← 新字段："subsidiary_of" 或 "other"
        source_id=edge_source_id,
        # ...
    )
```

**层 3 LLM 归一化移到 async 调用方**（`merge_nodes_and_edges`，已是 async）：

**BEFORE**（merge pipeline 不做关系归一化）：
```python
# merge_nodes_and_edges 内：
await _merge_edges_then_upsert(src_id, tgt_id, edges_data, ...)
```

**AFTER**（merge pipeline 加层 3 LLM 归一化，基于 relation_type）：
```python
# merge_nodes_and_edges 内（async，可以 await）：
from config.features.agent_side.graph_rag_path import RELATION_SCHEMA

for edge in edges_data:
    # G4 层 3: relation_type=="other" → LLM 跨语种归一化（keywords 不动）
    if edge.get("relation_type") == "other" and edge.get("keywords"):
        llm_result = await _maybe_llm_normalize_relation(
            edge["keywords"], edge.get("description", ""), global_config
        )
        if llm_result in RELATION_SCHEMA:
            edge["relation_type"] = llm_result  # LLM 判定是 canonical → 升级 relation_type
            # keywords 不动（仍是原始自由文本，搜索/FTS 不受影响）
        # else: LLM 也判定不是 canonical → relation_type 保持 "other"
await _merge_edges_then_upsert(src_id, tgt_id, edges_data, ...)
```

### G4-c 新增：LLM 跨语种归一化（未匹配时兜底）

文件：`skills/builtin/core/multimodal_rag/scripts/graph_rag/operate.py`（新增函数）

**BEFORE**：不存在

**AFTER**：
```python
async def _maybe_llm_normalize_relation(
    rel_type: str, description: str, global_config: dict
) -> str:
    """层 3: schema 别名未匹配时，调 LLM 做跨语种语义归一化。

    只对未匹配的关系调用（层 2 别名表漏的）——覆盖率从 ~95% 到 ~99%。
    fail-open：LLM 调用失败则保留原名（不影响索引）。
    """
    from config.features.agent_side.graph_rag_path import RELATION_SCHEMA
    canonical_names = ", ".join(RELATION_SCHEMA.keys())
    prompt = f"""Relation type: "{rel_type}"
Description: "{description}"
Canonical types: {canonical_names}
Is this relation type a synonym of any canonical type above?
Reply with ONLY the matching canonical name, or "other"."""
    try:
        llm = global_config.get("llm_model_func")
        if llm is None:
            return rel_type
        result = await llm(prompt)
        answer = str(result).strip().lower().replace(" ", "_")
        if answer in RELATION_SCHEMA:
            return answer
        return rel_type  # LLM 说 other 或无法匹配 → 保留原名
    except Exception:
        return rel_type  # fail-open
```

### G4-d 抽取 prompt 跨语种 canonical 词表（层 1，零额外调用）

文件：`skills/builtin/core/multimodal_rag/scripts/graph_rag/prompt.py:72`

**BEFORE**：
```python
  - `relationship_keywords`: One or more high-level keywords summarizing the relationship. Multiple keywords within this field must be separated by a comma `,`.
```

**AFTER**（跨语种强约束——LLM 读任意语种文档都输出 canonical 英文名）：
```python
  - `relationship_keywords`: One or more high-level keywords summarizing the relationship. Multiple keywords within this field must be separated by a comma `,`.
    **You MUST use these canonical English relation type names when the relationship matches, regardless of the document's language:**
    - `subsidiary_of` — ownership/subsidiary (e.g. Japanese 子会社, Chinese 子公司, Korean 자회사 → all output "subsidiary_of")
    - `part_of` — containment/composition (e.g. Chinese 组成部分 → "part_of")
    - `depends_on` — dependency (e.g. Chinese 依赖 → "depends_on")
    - `located_in` — geographic containment (e.g. Chinese 位于 → "located_in")
    - `owned_by` — ownership (e.g. Chinese 被收购 → "owned_by")
    Always output the canonical English name, never the original-language word.
    For relationships that don't match any canonical type, use descriptive snake_case English.
```

### G4-e path_search BFS 传递展开（正则换查表）

文件：`skills/builtin/core/multimodal_rag/scripts/graph_rag/path_search.py`

**BEFORE**（正则子串匹配 keywords，可能误匹配）：
```python
import re as _re
_TRANSITIVE_TYPES = GRAPH_RAG_PATH.get("transitive_relation_types", ())

def _is_transitive(edge_data: dict) -> bool:
    if not _TRANSITIVE_TYPES:
        return False
    edge_type = str(edge_data.get("keywords", "") or edge_data.get("edge_type", ""))
    return any(_re.search(pat, edge_type, _re.IGNORECASE) for pat in _TRANSITIVE_TYPES)
```

**AFTER**（查 relation_type 字段，不碰 keywords）：
```python
from config.features.agent_side.graph_rag_path import is_transitive_relation

def _is_transitive(edge_data: dict) -> bool:
    """查 RELATION_SCHEMA.transitive——基于 relation_type 字段，不碰 keywords。"""
    return is_transitive_relation(edge_data.get("relation_type", "other"))

# _expand 内逻辑不变：
# BFS 遇 _is_transitive(edge) → 记录传递源
# A→B (transitive) + B→C (transitive) → materialize A→C (inferred=true)
```

### G4 三层跨语种保障链（keywords 不动，relation_type 做分类）

```
层 1（G4-d prompt 跨语种约束，零 LLM 调用）：
  LLM 读任意语种文档 → 按指令输出 canonical 英文名到 keywords
  覆盖率 ~90%（LLM 语义理解，天然跨语种）
  位置: prompt.py（抽取时）
    ↓ 偶尔不遵守（keywords 里是 "子会社"）

层 2（G4-b classify_relation_type，sync，零 LLM 调用）：
  _handle_single_relationship_extraction 内调 classify_relation_type(keywords)
  查 RELATION_SCHEMA.aliases → keywords="子会社" → relation_type="subsidiary_of"
  keywords 不动（FTS/向量/搜索 照常用），relation_type 是新字段
  覆盖率 ~95%（叠加层 1）
  位置: operate.py:577（sync 抽取函数，纯 dict 查表，不加 await）
    ↓ 仍有漏（罕见语种 / 未收录同义词 → relation_type="other"）

层 3（G4-b merge pipeline _maybe_llm_normalize_relation，async，+1 LLM 调用/未匹配关系）：
  merge_nodes_and_edges 内（async）对 relation_type=="other" 的边调 LLM 归一化
  LLM 读 keywords 跨语种语义判断 → "자회사" → relation_type 升级为 "subsidiary_of"
  keywords 不动（仍是 "자회사"，搜索不受影响）
  覆盖率 ~99%（fail-open：失败保持 "other"）
  位置: operate.py merge_nodes_and_edges（async，可以 await）
    ↓ 入库的 relation_type 已是 schema key 或 "other"

传递判定（G4-e is_transitive_relation，查 relation_type）：
  RELATION_SCHEMA["subsidiary_of"].transitive == True → BFS 展开
  "other" → False → 不展开
```

### G4 测试
- `test_classify_alias_match`（keywords="is_subsidiary_of" → relation_type="subsidiary_of"）
- `test_classify_chinese`（keywords="子公司" → relation_type="subsidiary_of"）
- `test_classify_japanese`（keywords="子企業" → relation_type="subsidiary_of"）
- `test_classify_no_match_returns_other`（keywords="founded_by" → relation_type="other"）
- `test_keywords_not_modified`（classify 后 keywords 仍="founded_by"，FTS/搜索不受影响）
- `test_llm_normalize_cross_language`（mock LLM：keywords="자회사" → relation_type 升级 "subsidiary_of"，keywords 不变）
- `test_llm_normalize_failopen`（LLM raise → relation_type 保持 "other"）
- `test_is_transitive_relation_query_schema`（relation_type="subsidiary_of" → True；"other" → False）
- `test_transitive_closure_after_classification`（keywords="wholly_owned"→classify→relation_type="subsidiary_of"→BFS 展开）
- `test_other_relation_not_expanded`（relation_type="other" → is_transitive False → 不展开）
- `test_old_edge_without_relation_type`（旧边无 relation_type → setdefault "other" → 不展开）
- `test_inverse_relation`（可选：subsidiary_of 的 inverse=has_subsidiary 自动识别）

### G4 向后兼容
- `keywords` 字段完全不动 → FTS/向量/搜索 零影响
- `relation_type` 是新增字段；旧边无此字段 → `setdefault("other")` → is_transitive False → 不展开（=现状）
- 层 3 LLM 归一化默认 ON 但 fail-open（失败保持 "other"，不阻断索引）
- prompt 跨语种约束只引导不强制（LLM 仍可输出自由文本 keywords，层 2/3 兜底分类）

---

## P2-4：G5 ENTITY_SCHEMA（实体 lite schema + 类型约束传递）

### 审计结论：零功能损失（sherry 无在线用户，可重建索引）

sherry 已有 `entity_type` 字段（operate.py:523 LLM 抽取，:1955 merge 按 majority vote）。审计：

| 现有功能 | 用 entity_type？ | 覆写 entity_type 影响？ |
| --- | --- | --- |
| FTS shadow（`fts_shadow_index.py:35`） | ❌ 用 entity_name+content+keywords | ❌ 不影响 |
| 向量嵌入（`snkv_vector_impl.py:245`） | ❌ 用 content | ❌ 不影响 |
| merge majority vote（`operate.py:1955`） | ✅ 按 entity_type 投票 | ✅ **改进**：canonical 名更一致 |
| path_search | ❌ 不读 entity_type | ❌ 新增检查只对 transitive 展开 |
| 查询路径 | ❌ 不按 entity_type 过滤 | ❌ 不影响 |

**结论**：无在线用户 → 直接覆写 `entity_type` 为 canonical 名，不需要 `canonical_entity_type` 新字段。FTS/向量不用 entity_type，merge 会更一致。

### G5-a ENTITY_SCHEMA（同 RELATION_SCHEMA 模式）

文件：`config/features/agent_side/graph_rag_path.py`（与 RELATION_SCHEMA 同文件）

**BEFORE**：不存在

**AFTER**：
```python
ENTITY_SCHEMA: dict[str, dict] = {
    "company": {
        "aliases": ("corporation", "organization", "org",
                     "公司", "企业", "株式会社", "회사"),
        "properties": ("founded_at", "headquarters", "ceo"),
    },
    "person": {
        "aliases": ("individual", "human", "people",
                     "人物", "个人", "인물", "人物"),
        "properties": ("birth_date", "nationality", "occupation"),
    },
    "product": {
        "aliases": ("software", "tool", "service", "device",
                     "产品", "製品", "제품"),
        "properties": ("release_date", "manufacturer", "category"),
    },
    "location": {
        "aliases": ("place", "city", "country", "region",
                     "地点", "城市", "国家", "場所", "위치"),
        "properties": ("coordinates", "country", "population"),
    },
    # 自由实体（概念/事件/抽象/技术术语）不在 schema → entity_type="other"
}


def classify_entity_type(entity_type: str) -> str:
    """分类实体类型：匹配 schema → canonical 名；未匹配 → "other"。

    无在线用户 → 直接覆写 entity_type（FTS/向量不用此字段）。
    """
    if not entity_type:
        return "other"
    normalized = entity_type.strip().lower().replace(" ", "").replace("-", "_")
    for canonical, props in ENTITY_SCHEMA.items():
        if normalized == canonical:
            return canonical
        if normalized in props.get("aliases", ()):
            return canonical
    return "other"


def types_compatible_for_transitive(types: list[str]) -> bool:
    """传递闭包的类型兼容检查。

    - 全 "other" → pass（未分类实体，不拦）
    - 全同一 canonical → pass（类型一致，展开）
    - 不同 canonical → block（company vs person，不展开）
    """
    canonical_types = [t for t in types if t != "other"]
    if not canonical_types:
        return True  # 全 "other" → pass
    return all(t == canonical_types[0] for t in canonical_types)
```

### G5-b 抽取后覆写 entity_type（operate.py，sync，直接覆写不另加字段）

文件：`skills/builtin/core/multimodal_rag/scripts/graph_rag/operate.py:496`

`_handle_single_entity_extraction` 是 **sync**。无在线用户 → 直接覆写 `entity_type`（FTS/向量不用它）。

**BEFORE**（entity_type 是 LLM 自由抽取，不归一化）：
```python
        # Remove spaces and convert to lowercase
        entity_type = entity_type.replace(" ", "").lower()

        # ...
        return dict(
            entity_name=entity_name,
            entity_type=entity_type,         # ← LLM 自由抽取（"organization"/"公司"等）
            description=entity_description,
            source_id=chunk_key,
            file_path=file_path,
        )
```

**AFTER**（entity_type 直接覆写为 canonical 名）：
```python
        # Remove spaces and convert to lowercase
        entity_type = entity_type.replace(" ", "").lower()

        # G5: 覆写 entity_type 为 canonical 名（FTS/向量不用此字段，无在线用户可重建）
        from config.features.agent_side.graph_rag_path import classify_entity_type
        entity_type = classify_entity_type(entity_type)  # "organization"→"company"，"公司"→"company"

        # ...
        return dict(
            entity_name=entity_name,
            entity_type=entity_type,         # ← 覆写后的 canonical 名（"company" 或 "other"）
            description=entity_description,
            source_id=chunk_key,
            file_path=file_path,
        )
```

### G5-c path_search BFS 类型约束传递（G4-e 扩展）

文件：`skills/builtin/core/multimodal_rag/scripts/graph_rag/path_search.py`

**BEFORE（G4-e 版）**：只查 relation_type 的 transitive，不查 entity type

**AFTER（G5 扩展）**：transitive + entity type 兼容检查（直接读 entity_type，无新字段）
```python
from config.features.agent_side.graph_rag_path import (
    is_transitive_relation,
    types_compatible_for_transitive,
)

def _should_expand_transitive(
    edge_data: dict,
    src_node: dict | None,
    tgt_node: dict | None,
) -> bool:
    """传递闭包展开条件：relation transitive + entity type 兼容。"""
    if not is_transitive_relation(edge_data.get("relation_type", "other")):
        return False
    # G5: 类型兼容检查（直接读 entity_type，已覆写为 canonical 名）
    src_type = (src_node or {}).get("entity_type", "other")
    tgt_type = (tgt_node or {}).get("entity_type", "other")
    return types_compatible_for_transitive([src_type, tgt_type])

# _expand 内：
# 遇 _should_expand_transitive(edge, src_node, tgt_node) → 记录传递源
# BFS 取 src_node/tgt_node via graph.get_node()（path_search 已有此能力）
```

### G5-d 抽取 prompt 加 entity 类型词表

文件：`skills/builtin/core/multimodal_rag/scripts/graph_rag/prompt.py`（entity 抽取段）

**BEFORE**：无 entity 类型词表引导

**AFTER**（跨语种引导，同 G4-d 关系词表模式）：
```
When extracting entity types, prefer these canonical English type names 
regardless of the document's language:
- `company` — corporation/organization (Japanese 株式会社, Chinese 公司, Korean 회사)
- `person` — individual/human (Chinese 人物, Korean 인물)
- `product` — software/tool/device (Chinese 产品, Korean 제품)
- `location` — place/city/country (Chinese 地点, Korean 위치)
For entities that don't match any canonical type, use descriptive snake_case English.
```

### G5-e Phase 2 LLM dedupe 加 entity_type（增强，不改结构）

文件：`skills/builtin/core/multimodal_rag/scripts/graph_rag/operate.py`（Phase 2 Tier 3 LLM dedupe）

**BEFORE**（G4 Phase 2 Tier 3 prompt 不含 entity type）：
```python
    # Tier 3 LLM dedupe prompt:
    # "Is 'Apple Inc.' the same as '苹果公司'?"
```

**AFTER**（加 entity_type 到 prompt）：
```python
    # Tier 3 LLM dedupe prompt:
    # "Is 'Apple Inc.' (type: company) the same as '苹果公司' (type: company)?"
    # 类型一致提高 dedupe 置信度；类型不同降低误合并风险
```

### G5-f edge 校验（fail-open，不阻断索引）

文件：`skills/builtin/core/multimodal_rag/scripts/graph_rag/operate.py`（edge 入库前）

**BEFORE**：无类型校验

**AFTER**（fail-open warn，直接读 entity_type）：
```python
    # G5: 类型校验（warn only，不阻断）
    if edge.get("relation_type") in RELATION_SCHEMA:
        src_type = src_node.get("entity_type", "other")
        tgt_type = tgt_node.get("entity_type", "other")
        if src_type != "other" and tgt_type != "other" and src_type != tgt_type:
            logger.warning(
                f"schema validation: {edge['relation_type']} between "
                f"{src_type}→{tgt_type} (expected same type); edge kept but flagged"
            )
            # 不 reject——warn only（fail-open，不阻断索引）
```

### G5 测试
- `test_classify_entity_company`（"organization" → "company"）
- `test_classify_entity_chinese`（"公司" → "company"）
- `test_classify_entity_japanese`（"株式会社" → "company"）
- `test_classify_entity_no_match`（"software_framework" → "other"）
- `test_entity_type_overwritten`（抽取后 entity_type 是 canonical 名，不是 LLM 原始值）
- `test_types_compatible_all_other`（["other","other"] → True）
- `test_types_compatible_same_canonical`（["company","company"] → True）
- `test_types_compatible_different_canonical`（["company","person"] → False）
- `test_transitive_with_type_constraint`（company→company→company 展开；company→person 不展开）
- `test_edge_validation_warns_but_keeps`（company→person subsidiary_of → warn but edge stored）

### G5 简化说明（无在线用户）
- 直接覆写 `entity_type` 为 canonical 名（不需要 `canonical_entity_type` 新字段）
- 不需要旧数据兼容（无在线用户，重建索引即可）
- 不需要 `setdefault` 兜底
- FTS/向量不用 `entity_type` → 覆写零影响
- merge majority vote 在 canonical 名上投票 → 更一致（改进，非破坏）

---

## P3-1：F3 index integrity digest

文件：`skills/builtin/core/multimodal_rag/scripts/graph_rag/kg/snkv_doc_status_impl.py`

**BEFORE**：无 digest

**AFTER**（加 `integrity_digest()` 方法）：
```python
    async def integrity_digest(self) -> str:
        """Content-hash digest of all doc_status rows (sorted by doc_id)."""
        import hashlib
        docs = await self.get_docs_by_status(DocStatus.PROCESSED)
        lines = []
        for doc_id in sorted(docs):
            d = docs[doc_id]
            lines.append(f"{doc_id}|{d.content_hash}|{d.status}|{d.updated_at}")
        return hashlib.sha256("\n".join(lines).encode()).hexdigest()[:16]
```

---

## P3-2：F5 retention TTL + cascade

文件：`skills/builtin/core/multimodal_rag/scripts/graph_rag/kg/snkv_doc_status_impl.py`

**BEFORE**：无 expires_at

**AFTER**（doc_status 加 expires_at + sweeper）：
```python
    async def set_expires_at(self, doc_id: str, expires_at: str) -> None:
        """Set document expiry timestamp."""
        # 更新 doc_status 行加 expires_at 字段

    async def get_expired_docs(self, now: str) -> list[str]:
        """Return doc_ids where expires_at < now."""
        # 扫描所有 doc，返回过期的
```

Sweeper（新文件 `graph_rag/retention_sweeper.py`）：
```python
async def sweep_expired_docs(doc_status_storage, graph_storage):
    """Drop expired episodes + cascade edge invalidation."""
    expired = await doc_status_storage.get_expired_docs(_now_iso())
    for doc_id in expired:
        # Phase 4: drop episode + cascade
        episode_id = f"episode:{doc_id}"  # 或通过 episode 记录找
        await _purge_episode(graph_storage, episode_id)
```

---

## P3-3：F4 per-turn provenance

文件：`skills/builtin/core/multimodal_rag/scripts/rag_query.py`

**BEFORE**：query 不记检索来源

**AFTER**（写 trajectory rag_retrieval 事件）：
```python
async def query(question: str, parser: str = "mineru") -> str:
    rag = await get_rag_anything(parser=parser)
    res = await rag.aquery(question)
    # F4: 记录召回来源到 trajectory
    try:
        from agent.trajectory_events import emit_trajectory_event
        emit_trajectory_event("rag_retrieval", {
            "query": question,
            "answer": str(res)[:500],
            "contexts_count": len(getattr(res, "sources", [])),
        })
    except Exception:
        pass  # best-effort
    return f"[Answer] {res}"
```

---

## P3-4：F7 结构化 VLM 图像描述

### F7-a prompt 改 schema 输出

文件：`skills/builtin/core/multimodal_rag/scripts/graph_rag/raganything/prompt.py:69`

**BEFORE**（自由文本图像描述 prompt）：
```python
"You are an expert image analyst. Provide detailed, accurate descriptions."
```

**AFTER**（schema 化输出）：
```python
IMAGE_DESCRIPTION_PROMPT = """Analyze the image and return JSON only:
{"scene": "one-sentence scene summary",
 "objects": ["named objects visible"],
 "text_in_image": ["text strings visible in the image"],
 "caption": "one-sentence factual caption"}
If you cannot identify something, use empty string or empty list."""
```

### F7-b modalprocessors `_parse_response` 解析 schema

文件：`skills/builtin/core/multimodal_rag/scripts/graph_rag/raganything/modalprocessors.py:869+`

**BEFORE**（`_parse_response` 解析自由文本，返回 enhanced_caption + entity_info）：
```python
    response = await self.modal_caption_func(
        vision_prompt,
        image_data=image_base64,
        system_prompt=PROMPTS["IMAGE_ANALYSIS_SYSTEM"],
    )
    enhanced_caption, entity_info = self._parse_response(response, entity_name)
    return enhanced_caption, entity_info
```

**AFTER**（解析 JSON schema，objects/text_in_image 作为实体入库）：
```python
    response = await self.modal_caption_func(
        vision_prompt,
        image_data=image_base64,
        system_prompt=PROMPTS["IMAGE_ANALYSIS_SYSTEM"],
    )
    # F7: 尝试解析 JSON schema（fail-open 回退自由文本）
    try:
        import json
        schema = json.loads(response.strip().removeprefix("```json").removesuffix("```").strip())
        enhanced_caption = schema.get("caption", "") or schema.get("scene", "")
        entity_info = []
        # objects + text_in_image 作为实体
        for obj in schema.get("objects", []):
            if obj:
                entity_info.append({"entity_name": obj, "type": "object", "description": f"Object in image: {obj}"})
        for text in schema.get("text_in_image", []):
            if text:
                entity_info.append({"entity_name": text, "type": "text", "description": f"Text in image: {text}"})
        # scene 也作为实体
        scene = schema.get("scene", "")
        if scene:
            entity_info.append({"entity_name": entity_name or "image_scene", "type": "scene", "description": scene})
    except (json.JSONDecodeError, TypeError, KeyError):
        # fail-open: 回退到原自由文本解析
        enhanced_caption, entity_info = self._parse_response(response, entity_name)
    return enhanced_caption, entity_info
```

---

## P3-5：Phase 4 删除简化

文件：`skills/builtin/core/multimodal_rag/scripts/graph_rag/lightrag.py:2398`

**BEFORE**（`_purge_doc_chunks_and_kg`：chunk ID 交集重建）：
```python
# 复杂的 chunk ID 交集分类 + rebuild_knowledge_from_chunks
```

**AFTER**（drop episode + cascade）：
```python
async def _purge_episode(graph_storage, episode_id: str) -> None:
    """Phase 4: drop episode + cascade edge invalidation."""
    # 1. 找该 episode 的 MENTIONED_IN 边 → 删
    # 2. 找 episodes 字段含该 episode_id 的边 → 从 episodes 列表移除
    #    （如果 episodes 只剩这一个 → 删边或标 invalid_at）
    # 3. 删 episode 节点
    await graph_storage.delete_node(episode_id)  # SNKV 支持
```

---

## 执行顺序总表

| 序 | 项 | 文件 | 改动量 | 依赖 |
| --- | --- | --- | --- | --- |
| 1 | G1 path threshold+flow | path_search.py + graph_rag_path.py | 小 | 无 |
| 2 | F2+G3 sidecar+多粒度 | chunk_schema.py + lightrag.py + operate.py | 中 | 无 |
| 3 | F1 candidate_multiplier | lightrag.py QueryParam | 小 | F2/G3 |
| 4 | F6 embedding 校验 | snkv_vector_impl.py | 小 | 无 |
| 5 | Episode Phase 1 ✅ | episode.py + rag_index.py | 已完成 | 无 |
| 6 | Phase 2 entity 解析 | operate.py + entity_resolution.py | 大 | Phase 1 |
| 7 | Phase 3 edge 双时态 | operate.py | 大 | Phase 2 |
| 8 | Phase 3/4 查询过滤 | operate.py kg_query | 小 | Phase 3 |
| 9 | G4 传递闭包+RelationSchema | graph_rag_path.py + operate.py + path_search.py + prompt.py | 中 | G1 |
| 10 | G5 EntitySchema+类型约束 | graph_rag_path.py + operate.py + path_search.py + prompt.py | 中 | G4 |
| 11 | F3 digest | snkv_doc_status_impl.py | 小 | 无 |
| 12 | F5 TTL+sweeper | snkv_doc_status_impl.py + retention_sweeper.py | 中 | Phase 4 |
| 13 | F4 provenance | rag_query.py | 小 | 无 |
| 14 | F7 结构化 VLM | prompt.py + modalprocessors.py | 小 | 无 |
| 15 | Phase 4 删除简化 | lightrag.py | 中 | Phase 3 |

## 向后兼容汇总（sherry 无在线用户，可重建索引，无需旧数据兼容）
- G1 threshold=0 → 不剪（现状）；flow_beta=0 → 不归一化（现状）
- F2 sidecar 新字段：重建后即有
- G3 retrieval_granularity=auto 但无 summary 向量 → fallback chunk（现状）
- F1 multiplier=1.0 → effective_top_k=top_k（现状）
- F6 校验跳过坏向量，不阻断好向量入库
- Phase 2/3 edge 双时态：重建后边有 valid_at/invalid_at；查询默认过滤 invalid_at IS NULL
- G4 `keywords` 不动（FTS/向量/搜索用）→ 零影响；`relation_type` 新字段
- G5 `entity_type` 直接覆写为 canonical 名（FTS/向量不用此字段）→ 零影响；merge 更一致
- G5 `types_compatible_for_transitive`：全 "other" pass；不同 canonical block（新增能力）
- G5 edge 校验 fail-open（warn only）
- Phase 4 删除：drop episode + cascade
