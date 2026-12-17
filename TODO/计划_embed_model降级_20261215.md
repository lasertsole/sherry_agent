# 计划：embed_model 降级（借鉴 llm_wiki 产品的可选 embedding 模式）

- 日期：2026-12-15
- 动因：`build_embed_model()` 未配 embed 时 `raise RuntimeError`（`models/embed_model/text/core.py:45 _abort`），rag / context_engine / RAG eval 三个消费方直调无 guard，未配即崩。llm_wiki 产品的 embedding 是“可选 + 显式降级 + 回退 BM25 + 错误暴露”，sherry 应照此改造
- 范围：`models/embed_model/` + 三个消费方 + llm_wiki L-B（已在前一份计划标过）
- 直接实现判定：新增一个共享 helper + 各消费方 try/except，无新依赖、不改 embed 算法

## 现状（已核对）

| 点 | 现状 |
| --- | --- |
| `build_embed_model()`（`text/core.py:317`） | remote 模式缺 `EMBEDDING_API_BASE/KEY/NAME/PROVIDER` → `_abort` raise RuntimeError（:45）；不返回 None |
| rag | `graph_rag/sherry_adapter.py:47` 直调，无 guard → 未配即崩 |
| context_engine | `embeddings/indexer.py:28` 直调 → 崩 |
| RAG eval | `evals/graph_rag/suite.py:173` `LangchainEmbeddingsWrapper(build_embed_model())` → 崩 |
| llm_wiki 技能（当前） | 不用 embed（token LIKE），不受影响 |
| llm_wiki 产品（范本） | `embedding.ts:98` `if (!cfg.endpoint) return null`；`:389` `if (!cfg.enabled || !cfg.model) return {status:"empty"}`；`lastEmbeddingError` 暴露原因；搜索回退 BM25 |

## 借鉴点（从 llm_wiki 产品抽出）
1. **可选而非必配**：embedding 是 opt-in 能力，未配返回 None / empty，不抛
2. **失败暴露**：记录“为什么回退”，供 UI/日志展示（产品的 `getLastEmbeddingError()`）
3. **回退路径**：搜索在 embedding 不可用时回退到关键词/图召回，不阻断主流程

## 实现项

### E1 共享 `try_build_embed_model()` helper
- 位置：`models/embed_model/text/core.py`（新增）、`models/embed_model/text/__init__.py` re-export、`models/__init__.py` re-export
- 改法：
  ```python
  _last_embed_error: str | None = None

  def last_embed_error() -> str | None: return _last_embed_error

  def try_build_embed_model() -> CustomEmbedding | None:
      """Like build_embed_model() but returns None when embedding is unconfigured,
      instead of raising. Mirrors llm_wiki's `if (!cfg.endpoint) return null`."""
      global _last_embed_error
      try:
          model = build_embed_model()
          _last_embed_error = None
          return model
      except RuntimeError as exc:
          _last_embed_error = str(exc)
          logger.warning(f"[EmbedModel] embedding unavailable, degrading: {exc}")
          return None
      except ImportError as exc:  # llama_cpp 缺失等
          _last_embed_error = str(exc)
          logger.warning(f"[EmbedModel] embedding backend missing: {exc}")
          return None
  ```
- 不吞 local 模式的下载失败：`EMBEDDING_MODEL_LOCAL=true` 时 `build_embed_model()` 不 raise（`_detect_backend` 返回 local），下载在首次 embed 调用时发生——那是运行时错误，由 embed 调用方处理，不在 helper 层吞
- 测试（`tests/models/test_embed_model.py`）：`test_try_build_returns_none_when_unconfigured`（mock `build_embed_model` raise）、`test_try_build_returns_model_when_ok`、`test_last_embed_error_cleared_on_success`、`test_try_build_does_not_swallow_local_download_error`（mock local 模式首次 embed raise，断言 helper 本身返回 model）

### E2 rag 降级（`sherry_adapter.py`）
- 位置：`graph_rag/sherry_adapter.py:43 _embedding_func`、`:81 embedding_func=`
- 改法：
  - `_embedding_func` 改用 `try_build_embed_model()`；返回 None 时 rag **fail-fast 但不崩**：在 `get_rag_anything`（`core.py:162`）初始化时检测，None → raise 一个专用 `EmbeddingUnavailableError`（带 `last_embed_error()` 消息），由调用方（rag 工具/eval）捕获并降级，而不是在索引/查询中途崩
  - 可选第二步（中等）：rag “keyword-only 模式”——embedding 缺失时跳过向量召回，只用 entity FTS shadow + 图遍历。改动大，单列子任务，本计划只做 fail-fast
- 测试：`test_rag_init_fails_fast_without_embed`（断言 raise EmbeddingUnavailableError 而非 RuntimeError）、`test_rag_error_message_carries_reason`
- 验收：未配 embed 时 rag 启动报清晰错误“embedding unavailable: ...”，不崩在中途

### E3 context_engine 降级（`embeddings/indexer.py`）
- 位置：`context_engine/embeddings/indexer.py:26-28`
- 改法：改用 `try_build_embed_model()`；None → 跳过语义索引（记 warning + `last_embed_error`），MesMemory 的 FTS5 关键词检索仍可用（context_engine 本就有 FTS5）
- 测试：`test_indexer_skips_when_embed_unconfigured`、`test_indexer_warns_with_reason`
- 验收：未配 embed 时 context_engine 不崩，关键词检索不受影响

### E4 RAG eval 降级（`evals/graph_rag/suite.py`）
- 位置：`evals/graph_rag/suite.py:147,173`
- 改法：
  - `embed = try_build_embed_model()`
  - `embeddings = LangchainEmbeddingsWrapper(embed) if embed else None`
  - RAGAS `evaluate(..., metrics=[...])`：embed None 时**剔除依赖 embedding 的指标**（`AnswerRelevancy` 需要 embedding），保留 `Faithfulness`/`LLMContextRecall`/`ContextPrecision`（这三个是 LLM-judge，不强制 embedding——需按 ragas 0.4.3 实际依赖核对，若 `ContextPrecision` 也需 embedding 则一并剔除）
  - 报告里标注 `embedding_available: bool` 与被跳过的指标
- 测试：`test_eval_runs_without_embed_skips_embedding_metrics`、`test_eval_reports_embedding_unavailable`
- 验收：未配 embed 时 eval 仍跑完并产出部分指标报告，不崩

### E5 llm_wiki L-B（已在 `TODO/计划_llm_wiki_借鉴实现_20261215.md` 标过）
- 已改用 `try_build_embed_model()`；这里只确认与 E1 一致，不重复

## 不能直接做（需设计）
- rag keyword-only 模式（E2 第二步）：LightRAG 强依赖 `embedding_func`，改成“无 embed 时跳过向量召回、只用 FTS shadow + 图遍历”需改 operate.py 查询路径，单列子计划
- embedding 配置的 `enabled` 门（像产品的 `cfg.enabled`）：sherry 的 embed 配置在 `.models`，没有显式 enabled 开关；可加 `EMBEDDING_ENABLED` env（默认 true），但属配置层改动，先靠 try_build 的“未配即 None”实现同等效果

## 顺序与依赖
```text
E1（共享 helper）─→ E2/E3/E4（三消费方改用）─→ E5（对齐）
```
一批做完（都很小），E1 是其余的前提。

## 端到端验收
1. 不配 embed（`EMBEDDING_API_BASE` 空）：`try_build_embed_model()` 返回 None，`last_embed_error()` 非 None
2. rag `get_rag_anything()` raise `EmbeddingUnavailableError`（清晰消息），不在索引/查询中途崩
3. context_engine 不崩，MesMemory FTS5 检索正常
4. `uv run --group evals python evals/evals.py graph_rag` 跑完，报告含 `embedding_available: false` + 跳过的指标列表
5. 配上 embed：所有消费方恢复正常向量路径，`last_embed_error()` 清空
6. `tests/models/test_embed_model.py` + 相关 rag/context_engine/eval 测试全绿

## 风险与回滚
- E1 不改 `build_embed_model()` 本身（仍 raise），只加旁路 helper；现有显式调用方（已知配置就绪的场景）不受影响
- E2 fail-fast 改变了 rag 未配 embed 时的错误类型（RuntimeError → EmbeddingUnavailableError）：搜索调用方是否 catch RuntimeError 需排查；保留 `EmbeddingUnavailableError(RuntimeError)` 继承以兼容
- E4 剔除指标会让 eval 报告字段变动：baseline 比对（`check_rag_eval_baseline.py`）需按 `embedding_available` 分桶，避免误报回归
- local 模式下载失败不被 helper 吞（E1 测试覆盖），仍按运行时错误上抛
