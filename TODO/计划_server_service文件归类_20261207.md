# 计划：server/service/ 文件按功能归类到子目录

- 建档日期：2026-12-07
- 状态：**待执行**
- 目标：将 server/service/ 下 74 个平铺 .py 文件按功能收进 6 个子目录，顶层从 74 个文件降到 ~28 个
- 非目标：不改变任何运行时行为、不重命名公共 API——纯文件移动 + __init__.py 重新导出

---

## 0. 现状

`server/service/` 有 74 个 .py 文件平铺，加 2 个已有子目录（`browser_manager/`、`effects/`）。文件按名字前缀有自然聚类但物理上混在一起。

已有的子目录化先例：
- `browser_manager/`（10 文件）——browser_manager.py 拆包，`__init__.py` 重新导出
- `effects/`（4 文件）——重启 effects 层

---

## 1. 归类方案

### 1.1 目标结构

```
server/service/
├── __init__.py              # 重新导出全部公共 API（外部消费者零修改）
├── browser_manager/         # 已有（追加 browser_cdp.py）
├── effects/                 # 已有（不变）
│
├── session/                 # 会话生命周期（12 文件 → 12 文件）
│   ├── __init__.py
│   ├── cleanup.py           # ← session_cleanup_service.py
│   ├── dir_sweep.py         # ← session_dir_sweep.py
│   ├── orphan_sweep.py      # ← orphan_session_sweep.py
│   ├── project.py           # ← session_project_service.py
│   ├── report.py            # ← session_report_service.py
│   ├── settings_kv.py       # ← session_settings_kv.py
│   ├── settings.py          # ← session_settings_service.py
│   ├── expert_snapshot.py   # ← session_expert_snapshot.py
│   ├── from_expert.py       # ← session_from_expert.py
│   ├── team_binding.py      # ← team_session_service.py
│   ├── checkpoint.py        # ← checkpoint_maintenance.py
│   └── registry_migration.py # ← registry_migration.py
│
├── stream/                  # 轮次/流执行管线（8 文件）
│   ├── __init__.py
│   ├── messages.py          # ← messages.py（1,045 行，最大）
│   ├── dispatch.py          # ← stream_dispatch.py（1,033 行）
│   ├── driver.py            # ← stream_driver.py
│   ├── diag.py              # ← stream_diag.py
│   ├── ws_driver.py         # ← ws_turn_stream_driver.py
│   ├── turn_runner.py       # ← turn_runner.py（715 行）
│   ├── trajectory.py        # ← trajectory_store.py（543 行）
│   └── input_queue.py       # ← input_queue_service.py（498 行）
│
├── models/                  # 模型管理（8 文件）
│   ├── __init__.py
│   ├── config.py            # ← models_config.py
│   ├── caps.py              # ← model_caps_service.py
│   ├── download_events.py   # ← model_download_events.py
│   ├── downloads.py         # ← model_downloads_service.py
│   ├── override.py          # ← model_override_service.py
│   ├── roles.py             # ← model_roles_service.py
│   ├── test.py              # ← model_test_service.py
│   └── code_embedder.py     # ← code_embedder_service.py
│
├── skills/                  # 技能扫描与脚手架（6 文件）
│   ├── __init__.py
│   ├── scanner.py           # ← skill_scanner.py
│   ├── scan_backend.py      # ← skill_scan_backend.py
│   ├── scan_cache.py        # ← skill_scan_cache.py
│   ├── scan_model.py        # ← skill_scan_model.py
│   ├── scan_policy.py       # ← skill_scan_policy.py
│   └── scaffold.py          # ← skill_scaffold_service.py
│
├── interrupt/               # 中断/断点/恢复（4 文件）
│   ├── __init__.py
│   ├── marker.py            # ← interrupt_marker.py
│   ├── reason.py            # ← interrupt_reason.py
│   ├── resumable.py         # ← resumable_breakpoint.py
│   └── boot_recovery.py     # ← boot_recovery.py
│
├── config/                  # 配置服务（8 文件）
│   ├── __init__.py
│   ├── env.py               # ← env.py
│   ├── sherry.py            # ← sherry_config.py
│   ├── agent.py             # ← agent_config_service.py
│   ├── network.py           # ← network_config.py
│   ├── lsp.py               # ← lsp_config_service.py
│   ├── extraction.py        # ← extraction_settings_service.py
│   ├── thinking_mode.py     # ← thinking_mode_service.py
│   └── thinking_mapping.py  # ← thinking_mapping_service.py
│
│   ── 以下保留在顶层（各自独立，无自然分组）──
├── auth_service.py          # 认证（独立）
├── auto_turn.py             # 自动轮次触发
├── side_chat_service.py     # Side chat
├── token_budget_service.py  # 预算
├── memory.py                # 记忆文件读写（极小）
├── memory_entries.py        # 记忆条目
├── asset_library_service.py # 资产库
├── wasm_plugin_service.py   # WASM 插件
├── heartbeat.py             # 心跳
├── heartbeat_control.py     # 心跳控制
├── access_mode_service.py   # 访问模式
├── audio_transcribe_service.py # 语音转写
├── custom_commands_service.py  # 自定义命令
├── download_state.py        # 下载状态
├── file_store.py            # 文件存储
├── git_graph_service.py     # Git 图
├── lane_lifecycle.py        # 并发 lane 生命周期
├── mcp_service.py           # MCP
├── project_files_service.py # 项目文件
├── sandbox_health.py        # 沙箱健康
├── search_backend_service.py # 搜索后端
├── startup.py               # 启动
├── system_folders_service.py # 系统文件夹
├── user_terminal_service.py # 用户终端
├── workplace.py             # 工作区 persona
├── context_usage_service.py # 上下文使用
└── browser_cdp.py → 移入 browser_manager/
```

### 1.2 统计

| 位置 | 文件数 |
|---|---|
| session/ | 12 |
| stream/ | 8 |
| models/ | 8 |
| skills/ | 6 |
| interrupt/ | 4 |
| config/ | 8 |
| browser_manager/（追加 1） | 11 |
| 顶层保留 | ~26 |
| effects/（不变） | 4 |
| **合计** | **~87（含 __init__.py）** |

顶层从 **74 个 .py 文件 → ~26 个**，减少 65%。

### 1.3 文件重命名规则

移动时去掉冗余后缀：
- `session_cleanup_service.py` → `session/cleanup.py`（去掉 `session_` 前缀和 `_service` 后缀）
- `stream_dispatch.py` → `stream/dispatch.py`（去掉 `stream_` 前缀）
- `model_caps_service.py` → `models/caps.py`（去掉 `model_` 前缀和 `_service` 后缀）
- `skill_scanner.py` → `skills/scanner.py`
- `interrupt_marker.py` → `interrupt/marker.py`

例外：`messages.py`、`turn_runner.py`、`trajectory_store.py` 保持原名（它们的名字不含可去的前缀）。

---

## 2. __init__.py 重新导出策略

### 2.1 每个子目录的 __init__.py

```python
# server/service/session/__init__.py
from .cleanup import *  # noqa
from .dir_sweep import *  # noqa
from .orphan_sweep import *  # noqa
# ... 每个文件
```

### 2.2 父 __init__.py 更新

```python
# server/service/__init__.py
# 从子目录重新导出，保持外部 API 不变
from .session import (
    cleanup_session as cleanup_session,          # 原 session_cleanup_service
    sweep_session_dir as sweep_session_dir,      # 原 session_dir_sweep
    # ... 所有 session/ 公共函数
)
from .stream import (
    async_generate as async_generate,            # 原 messages
    continue_generation as continue_generation,  # 原 messages
    # ... 所有 stream/ 公共函数
)
from .models import (
    read_models_config as read_models_config,    # 原 models_config
    # ...
)
# ... 其他子目录

# 顶层保留的模块直接导入
from .auth_service import ...
from .auto_turn import ...
from .heartbeat import ...
# ...
```

### 2.3 外部消费者零修改

外部代码（`server/trigger/`、`agent/`、`server/__main__.py`）有两种导入方式：

| 导入方式 | 示例 | 拆包后 |
|---|---|---|
| `from server.service import X` | `from server.service import async_generate` | ✅ 不变（__init__.py 重新导出） |
| `from server.service.X import Y` | `from server.service.trajectory_store import ...` | ⚠️ 需更新路径 → `from server.service.stream.trajectory import ...` |

**直接路径导入的消费者需要更新**（约 15-20 处，见下方清单）。

---

## 3. 直接路径导入的消费者清单

从外部消费者分析，以下使用 `from server.service.<module> import` 直接路径：

| 消费者文件 | 导入路径 | 新路径 |
|---|---|---|
| `trigger/ws/messages.py:18` | `from server.service.stream_driver` | `from server.service.stream.driver` |
| `trigger/ws/messages.py:19` | `from server.service.stream_diag` | `from server.service.stream.diag` |
| `trigger/ws/messages.py:20` | `from server.service.stream_dispatch` | `from server.service.stream.dispatch` |
| `trigger/ws/messages.py:21` | `from server.service.trajectory_store` | `from server.service.stream.trajectory` |
| `trigger/ws/messages.py:231,583,629` | `from server.service.resumable_breakpoint` | `from server.service.interrupt.resumable` |
| `trigger/ws/trajectory_ws.py:32` | `from server.service.trajectory_store` | `from server.service.stream.trajectory` |
| `trigger/http/trajectory.py:11` | `from server.service.trajectory_store` | `from server.service.stream.trajectory` |
| `trigger/http/terminal.py:32` | `from server.service.user_terminal_service` | 不变（保留顶层） |
| `trigger/http/teams.py:138,160,173` | `from server.service.team_session_service` | `from server.service.session.team_binding` |
| `trigger/http/skills/scaffold.py:9` | `from server.service.skill_scaffold_service` | `from server.service.skills.scaffold` |
| `trigger/http/skills/lifecycle.py:13` | `from server.service.skill_scanner` | `from server.service.skills.scanner` |
| `trigger/subagent/core.py:27,33` | `from server.service.orphan_session_sweep` | `from server.service.session.orphan_sweep` |

这些是运行时 lazy import（在函数体内），更新路径即可。

---

## 4. 执行策略

### 4.1 分批迁移（每批独立验证）

| 批次 | 子目录 | 文件数 | 风险 |
|---|---|---|---|
| 1 | `skills/` | 6 | 低（消费者少） |
| 2 | `interrupt/` | 4 | 低 |
| 3 | `config/` | 8 | 中（env/sherry_config 被 __init__.py 导出） |
| 4 | `models/` | 8 | 中 |
| 5 | `session/` | 12 | 中高（team_session 有外部直接导入） |
| 6 | `stream/` | 8 | 高（messages.py 1,045 行，多个直接导入） |
| 7 | `browser_cdp.py → browser_manager/` | 1 | 低 |

### 4.2 每批步骤

1. 创建子目录 + `__init__.py`
2. `git mv` 文件到子目录（保留 git 历史）
3. 重命名文件（去冗余前缀/后缀）
4. 更新子目录 `__init__.py` 重新导出
5. 更新父 `server/service/__init__.py` 从子目录导入
6. grep + 更新外部直接路径导入
7. 验证

### 4.3 每批验证

```bash
# 导入检查
uv run --no-sync python -c "from server.service import async_generate, read_models_config"
uv run --no-sync python -c "from server.service.stream.trajectory import ..."

# import-linter 契约
uv run --no-sync lint-imports

# 相关测试
uv run --no-sync pytest tests/server/ -q

# 类型检查
uv run --no-sync basedpyright server/service/

# 残留旧路径检查
grep -rn "from server.service\.\(session_cleanup\|stream_dispatch\|model_caps\|skill_scanner\|interrupt_marker\|resumable_breakpoint\)" server/ agent/ --include="*.py"
```

---

## 5. 文件改动清单

### 新增

| 文件 | 说明 |
|---|---|
| `server/service/session/__init__.py` | 重新导出 |
| `server/service/stream/__init__.py` | 重新导出 |
| `server/service/models/__init__.py` | 重新导出 |
| `server/service/skills/__init__.py` | 重新导出 |
| `server/service/interrupt/__init__.py` | 重新导出 |
| `server/service/config/__init__.py` | 重新导出 |

### 移动 + 重命名（46 文件）

见 §1.1 目标结构。用 `git mv` 保留历史。

### 修改

| 文件 | 改动 |
|---|---|
| `server/service/__init__.py` | 从子目录重新导出（替换直接模块导入） |
| `server/service/browser_manager/__init__.py` | 追加 browser_cdp 的重新导出 |
| ~15 个外部消费者 | 更新直接路径导入（见 §3 清单） |

### 不变

- `effects/` 子目录
- 顶层保留的 ~26 个 .py 文件
- 所有测试文件（测试通过 `from server.service import X` 导入，__init__.py 重新导出覆盖）

---

## 6. 风险

| 风险 | 缓解 |
|---|---|
| `from server.service.X import Y` 直接路径断裂 | §3 清单覆盖全部直接导入；每批后 grep 检查残留 |
| `__init__.py` 重新导出遗漏名称 | 对比新旧 __init__.py 的 `__all__`；导入检查验证 |
| import-linter 契约路径变化 | 契约里的模块路径更新为新路径；import-linter 每批验证 |
| `messages.py` 1,045 行移动后导入断裂 | 放在最后一批（批次 6），前面积累了经验 |
| 文件重命名导致 git blame 断裂 | `git mv` 保留历史；`git log --follow` 可追溯 |
