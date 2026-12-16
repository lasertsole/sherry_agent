# 计划：sherry RAG eval 补齐

- 日期：2026-12-15
- 对象：`evals/graph_rag/`（`suite.py` + `multihop_bench.py`）+ `evals/evals.py`
- 对照：LinkSense 无 RAG eval；sherry 已有两层，但缺经典 IR 指标、检索器独立评估、回归门禁、多模态语料。本份补这些
- 直接实现判定：小且隔离、无新模型依赖、可用现有 `fallback_txt` 管线 + `QueryParam.top_k`（`lightrag.py:189`）+ `scripts/checks/` ratchet 模式验证

## 现状（已核对）
- `suite.py`：3 篇合成 txt（zenith/deeppath/atlas9）+ 4 个单跳 QA（`QA_PAIRS:86`）；`fallback_txt` parser；RAGAS 4 指标（`suite.py:179` Faithfulness/AnswerRelevancy/LLMContextRecall/ContextPrecision）；产物 `evals/results/graph_rag/<run_id>/{eval_report.json,ragas_scores.csv}`；`uv run --group evals python evals/evals.py graph_rag`
- `multihop_bench.py`：20 篇合成 + 干扰名；确定性 bridge-token recall（`multihop_bench.py:280`，context/answer_bridge_recall、all_bridges_rate、control_accuracy）；modes `mix/path`；支持 `--work-dir` + `--label` before/after 对比
- `QueryParam`：`top_k`（`lightrag.py:189`）、`chunk_top_k`（192）、`only_need_context`（2033）—— k 扫描与检索器独立评估的入口都在
- `evals/evals.py`：按名分发（`"graph_rag": "evals.graph_rag.suite"`，22 行）
- ratchet 先例：`scripts/checks/check_fsm_coverage.py` + `fsm_coverage_baseline.json`

## 缺口清单

| # | 项 | 现状 | 补法 | 直接实现 | 工作量 |
| --- | --- | --- | --- | --- | --- |
| E1 | 经典 IR 指标 | 只有 RAGAS（LLM-judge context_recall/precision） | 新 harness：recall@k/precision@k/MRR/NDCG/hit_rate@k，gold passage set，确定性 | ✅ | 中 |
| E2 | k 扫描 | 固定 top_k | top_k=1,3,5,10 扫描，输出 recall@k 曲线 | ✅ | 小 |
| E3 | 检索器独立评估 | suite 把检索+生成耦合（`query` 返回 answer） | 只调 `aquery(only_need_context=True)`，评召回 context 对 gold，不跑生成 | ✅ | 小 |
| E4 | latency/cost | 无 | per-query 检索延迟、indexing 时间、token usage 维度 | ✅ | 小 |
| E5 | 答案正确性 | 只有 RAGAS faithfulness（幻觉） | 加 EM/F1（确定性）+ LLM-judge correctness（auxiliary LLM）对 gold answer | ✅ | 小 |
| E6 | mode 对比扩展到 suite | 只有 multihop_bench 比 mode | suite 按 `mix/local/global/hybrid/path` 跑并对比 | ✅ | 小 |
| E7 | 回归基线/棘轮 | 每 run_id 归档，无比对/门禁 | `scripts/checks/check_rag_eval_baseline.py` + `rag_eval_baseline.json`，advisory→blocking | ✅ | 中 |
| E8 | gold-context 标注 | `QA_PAIRS` 只有 answer reference | 每个 QA 标 gold passages/entities（确定性 recall 用） | ✅ | 小 |
| E9 | 扩充合成语料 | 3+20 篇短 txt | 加到 ~50 篇，更多干扰实体 + 多跳桥 + 单跳/定义型 | ✅ | 小 |
| E10 | per-category 报告 | 无分类 | 按题型（单跳/多跳/事实/定义）分组报指标 | ✅ | 小 |
| E11 | 真实多模态语料 | 只 `fallback_txt` | PDF（mineru）/表格（table_markup）/图像（modal processor）eval 路径 | ❌（需 mineru 模型 + 标注数据） | 大 |
| E12 | citation/grounding | 无 | 答案 span→source passage 映射 + LLM-judge 引用正确性 | ❌（需设计） | 中大 |

## 可直接实现子集（本会话内可写代码 + 跑 `uv run --group evals`）

E1–E10。核心是新增一个**检索器独立、确定性、带 gold 标注**的 harness，与现有 RAGAS suite 并列。

### E8 + E9 gold 标注 + 扩充语料（先做，是其他项的基础）
- 位置：`evals/graph_rag/suite.py` CORPUS（60）/ QA_PAIRS（86）
- 改法：
  - `QA_PAIRS` 升级为 `list[QAItem]`，`QAItem = {question, reference, gold_passages: list[str], gold_entities: list[str], category: "single_hop"|"multi_hop"|"definition"|"factual", hops: int}`
  - CORPUS 扩到 ~50 篇，保留现有 + 新增干扰实体（同名歧义、跨主题桥）
  - `multihop_bench.py` 的 bridge_tokens 并入 `gold_entities`，统一标注源
- 测试：`tests/evals/test_graph_rag_corpus.py`——`test_every_qa_has_gold_passages`、`test_gold_passages_exist_in_corpus`、`test_categories_covered`

### E1 + E3 检索器独立 IR harness
- 新建 `evals/graph_rag/retrieval_metrics.py`：
  - 复用 `_collect_samples` 的索引流程，但不跑 `query`（生成）；对每个 QA 调 `rag.lightrag.aquery(question, QueryParam(only_need_context=True, mode=m, top_k=k))` 取 context
  - 把返回 context 切回 passage（按文档名/段落边界匹配 gold_passages）
  - 计算 `recall@k`、`precision@k`、`hit_rate@k`、`MRR`、`NDCG@k`（纯函数，确定性）
  - 输出 `evals/results/graph_rag/<run_id>/retrieval_metrics.json` + csv
- 测试：`tests/evals/test_retrieval_metrics.py`——`test_recall_at_k_perfect`（gold 全召回=1.0）、`test_recall_at_k_partial`、`test_mrr_order`、`test_ndcg_discount`

### E2 k 扫描
- `retrieval_metrics.py` 加 `--top-ks 1,3,5,10`：对每个 k 跑一遍 `aquery`，输出 `recall@k` 曲线表 + `rag_eval_recall_curve.csv`
- 测试：`test_k_scan_monotonic_nonincreasing`（recall@k 单调非降）

### E4 latency/cost
- `retrieval_metrics.py`：每个 query 包 `time.perf_counter()`；indexing 段单独计时；token usage 从 `aquery` 返回的 usage 字段（若有）或 `provider_token_usage` 估算
- 输出加 `latency_p50/p95_ms`、`indexing_s`、`tokens_per_query`
- 测试：`test_latency_recorded_positive`

### E5 答案正确性
- `suite.py`：在 RAGAS 之外加 `answer_correctness`：
  - EM/F1：对 `reference` 做分词后 EM 与 F1（确定性）
  - LLM-judge correctness：auxiliary LLM 二分类 `correct|partial|wrong`（fail-open 到 None）
- 输出加 `em`、`f1`、`llm_correctness` 列
- 测试：`tests/evals/test_answer_correctness.py`——`test_em_exact`、`test_f1_partial`、`test_llm_correctness_stubbed`

### E6 mode 对比
- `suite.py` `main()`：把单 mode `mix` 改为 `for mode in ["mix","local","global","hybrid","path"]`，每 mode 跑 RAGAS + IR 指标，报告按 mode 分组
- 测试：`test_suite_runs_all_modes`（mock pipeline，断言每 mode 有行）

### E10 per-category 报告
- `retrieval_metrics.py` + `suite.py`：按 `QAItem.category` 分组聚合（recall@k、faithfulness、em 各 category 均值）
- 输出 `by_category` 表
- 测试：`test_by_category_groups_present`

### E7 回归基线/棘轮
- 新建 `scripts/checks/check_rag_eval_baseline.py`：读最新 `evals/results/graph_rag/<latest>/retrieval_metrics.json` + `eval_report.json`，与 `scripts/checks/rag_eval_baseline.json` 比；`recall@5`、`context_recall`、`faithfulness` 低于 baseline 阈值 → 报 findings
- `--update` 重建 baseline（仿 `check_fsm_coverage.py --update`）
- 接入 `ci.yml` advisory（evals group 可用时才跑）
- 测试：`tests/scripts/test_check_rag_eval_baseline.py`——`test_no_regression_passes`、`test_regression_flagged`、`test_update_rebaselines`

## 不能直接实现（需环境/设计）
- E11 真实多模态语料：需 mineru 模型可用 + PDF/图像/表格标注数据集；先出“语料采集子计划”
- E12 citation/grounding：答案 span→source 映射需设计标注格式与 LLM-judge prompt；先出设计子计划

## 顺序与依赖
```text
E8/E9（gold 标注 + 扩充语料）─┐
E1/E3（IR harness）─→ E2（k 扫描）─→ E4（latency）─→ E10（by category）─┐
E5（答案正确性）─┐                                                  │
E6（mode 对比）─┴→ E7（baseline 棘轮，消费所有指标）◀──────────────────┘
```
建议批次：
1. 第一批：E8/E9（语料 + gold）→ E1/E3（IR harness）→ E2（k 扫描）
2. 第二批：E4（latency）→ E5（答案正确性）→ E6（mode）→ E10（category）
3. 第三批：E7（baseline 棘轮，兜底）

## 端到端验收
1. `uv run --group evals python evals/graph_rag/retrieval_metrics.py` 产出 `recall@k/precision@k/MRR/NDCG/hit_rate@k` + k 扫描曲线 + latency
2. `uv run --group evals python evals/evals.py graph_rag` 报告含 RAGAS 4 指标 + EM/F1/LLM-correctness + by-category + per-mode
3. 每个 QA 有 `gold_passages`/`gold_entities`/`category`，且 gold passage 真实存在于语料
4. `scripts/checks/check_rag_eval_baseline.py` advisory 退出 0；`--strict` 在 recall@5 回退时退出 1；`--update` 重建 baseline
5. `tests/evals/test_*` + `tests/scripts/test_check_rag_eval_baseline.py` 全绿
6. 语料 ≥ 50 篇，含同名干扰与跨主题多跳桥

## 风险与回滚
- gold passage 标注主观：先由人工标注，review 后冻结进 baseline；标注变更需 `--update`
- RAGAS 依赖 `evals` group（非默认环境）：IR harness 不依赖 RAGAS，可单独跑，CI 在 evals group 不可用时跳过 E7
- mode 扫描会增加运行时间：默认只跑 `mix`+`path`，`--modes all` 才全跑
- latency 受机器波动：baseline 用 p50/p95 容差带，非绝对值
- LLM-judge correctness 受模型波动：标 `llm_correctness` 为 advisory，不进 blocking 阈值
