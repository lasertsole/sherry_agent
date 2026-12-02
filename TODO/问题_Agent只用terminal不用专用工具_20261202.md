# 问题：Agent 只用 terminal 不用 Sherry 专用工具体系

- 日期：2026-12-02
- 模型：Qwen3.8-27B-VL（InferHub 代理 v1 endpoint）
- 任务：mnamer-daemon-watch-lifecycle（DeepSWE Python 题）
- 结果：33 次工具调用全是 terminal，0 次 read_file/write_file/patch_file/code-intel/todowrite/taskflow

---

## 1. 工具调用分布

| 工具 | 调用次数 | 说明 |
|------|:--------:|------|
| terminal | 32 | 全部用 shell 命令（ls/cat/grep）探索代码 |
| read_file | 0 | 没用 Sherry 的文件读取工具 |
| search_files | 0 | 没用 Sherry 的搜索工具 |
| write_file | 0 | 没写文件 |
| patch_file | 0 | 没写文件 |
| code-intel（explore/lsp_*） | 0 | 没用代码智能工具 |
| todowrite | 0 | 没 plan |
| taskflow | 0 | 没 plan |

## 2. 根因

### DelegationPressure 不计数 terminal

```python
# config/features/agent_side/delegation_pressure.py
DELEGATION_PRESSURE = {
    "pressure_tools": ("read_file", "search_files", ...),  # terminal 不在里面！
}
```

terminal 不在 `pressure_tools` 列表里，所以模型可以无限用 terminal 读代码而不触发 DelegationPressure 的"别只读不写"提醒。

### 模型行为

模型用 `terminal` 跑 `cat`/`grep`/`ls` 探索代码（32 次），读完不知道怎么用 `write_file`/`patch_file` 写代码，最后产出文本结束 turn。

### 简单任务验证

同一个模型在简单任务（"加 greet 函数到 __main__.py"）上能正确调 `read_file` + `patch_file` + `write_file`——说明模型支持工具调用，但对复杂任务选择用 terminal 探索而不是 Sherry 专用工具。

## 3. 待验证

- 用 ZCode agent（D:\selfProj\ZCode）以同样模型跑同一道题，看是否也只用 terminal
- 对比 Sherry 和 ZCode 的工具使用差异
- 确认是模型问题还是 harness 问题

## 4. 证据

- mnamer 真实任务日志：33 次 terminal，0 次专用工具
- 简单任务日志：read_file + patch_file + write_file 都成功
- DeepSeek-V4-Flash 同样行为（49 次工具调用，全读不写）
