# ADR-0005：上下文淘汰采用头尾保留预览

- 日期：2026-12-09
- 状态：已采纳
- 决策者：项目维护者

## 背景

长会话会逼近模型上下文窗口。粗暴截断会丢掉开头的系统提示与角色约束，也会丢掉最近几轮的指令；按 token 比例一刀切则在不同模型（不同窗口、不同输出预算）下行为不一致。需要一个跨模型一致、且尽量保留“开头约束 + 最近上下文”的淘汰策略。

## 决策

由 `agent/middlewares/summarization/thresholds.py` 作为唯一阈值来源：当设置 `MAIN_LLM_MAX_OUTPUT_TOKEN` 时，压缩线为 `context_window - max_output`（完整输入预算）；未设置时保留旧的 80% 行为。`GET /context_usage` 暴露 `compress_ratio = compress_tokens/window`，UI 的环形线/百分比统一读该值，不再用本地 0.8。`microcompact` 在 60 分钟空闲或接近阈值时，把标记为 `compactable` 的旧工具结果替换为占位文本（保留最新 5 条），媒体与已清理结果不动。输出上限在启动、`built_agent()`/spawn、模型构建和 `/models-config` 保存四处校验，且必须小于对应上下文窗口。配合 provider prompt caching 复用稳定前缀。

## 后果

正面：系统提示与近期消息稳定可见，跨模型阈值一致，工具大结果不再撑爆窗口。负面：中间历史会被摘要或清除，复杂多轮推理的可追溯性下降；`output >= window` 必须被拒绝，否则压缩线为负会导致运行时异常；head/tail 的保留比例需要随模型调参。
