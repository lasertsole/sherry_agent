# 计划：server/service/ 顶层剩余文件最后一轮分组

- 建档日期：2026-12-09
- 状态：**待执行**
- 背景：另一个会话已将 74 个平铺文件分组到 8 个子目录（session/ browser_manager/ config/ models/ stream/ skills/ interrupt/ effects/），顶层剩 27 个。本计划做最后一轮合并
- 预期效果：顶层从 27 → 22，剩余均为独立服务

---

## 0. 当前状态

顶层 27 个 .py 文件，其中 2 组有自然关联性：

| 组 | 文件 | 行数 | 关联性 |
|---|---|---|---|
| **memory/** | `memory.py` + `memory_entries.py` | 14 + 419 | 都是记忆文件读写 |
| **lifecycle/** | `heartbeat.py` + `heartbeat_control.py` + `auto_turn.py` | 251 + 98 + 388 | 都是后台生命周期管理（心跳 + 自动轮次） |

其余 22 个是各自独立的服务，无自然分组。

---

## 1. 合并方案

### 1.1 `memory/`

```
server/service/memory/
├── __init__.py          # 重新导出 read_memory_files / write_memory_files
├── files.py             # ← memory.py（记忆文件读写，14 行）
└── entries.py           # ← memory_entries.py（记忆条目 CRUD，419 行）
```

移动时重命名：
- `memory.py` → `memory/files.py`（去掉和目录同名的冗余前缀）
- `memory_entries.py` → `memory/entries.py`（去掉 `memory_` 前缀）

### 1.2 `lifecycle/`

```
server/service/lifecycle/
├── __init__.py          # 重新导出
├── heartbeat.py         # ← heartbeat.py（心跳任务，251 行）
├── heartbeat_control.py # ← heartbeat_control.py（心跳控制，98 行）
└── auto_turn.py         # ← auto_turn.py（自动轮次触发，388 行）
```

文件名保留（没有冗余前缀可去）。

---

## 2. 外部消费者更新

### 2.1 直接路径导入

```bash
# 找出谁直接 import 这些文件
grep -rn "from server.service.memory import\|from server.service.memory_entries\|from server.service.heartbeat\|from server.service.heartbeat_control\|from server.service.auto_turn" \
  server/ agent/ --include="*.py" 2>/dev/null | grep -v __pycache__
```

需更新的路径：
- `from server.service.memory import` → `from server.service.memory.files import`（或 `from server.service.memory import`，如果 `__init__.py` 重新导出）
- `from server.service.memory_entries import` → `from server.service.memory.entries import`
- `from server.service.heartbeat import` → `from server.service.lifecycle.heartbeat import`
- `from server.service.heartbeat_control import` → `from server.service.lifecycle.heartbeat_control import`
- `from server.service.auto_turn import` → `from server.service.lifecycle.auto_turn import`

### 2.2 __init__.py 重新导出

如果 `server/service/__init__.py` 重新导出了这些模块的函数，需要更新导入路径：

```python
# server/service/__init__.py 改前
from .memory import read_memory_files as read_memory_files, write_memory_files as write_memory_files
from .heartbeat import process_heartbeat_task as process_heartbeat_task, ...

# 改后
from .memory.files import read_memory_files as read_memory_files, write_memory_files as write_memory_files
from .lifecycle.heartbeat import process_heartbeat_task as process_heartbeat_task, ...
```

---

## 3. 文件改动

### 移动

| 原路径 | 新路径 |
|---|---|
| `server/service/memory.py` | `server/service/memory/files.py` |
| `server/service/memory_entries.py` | `server/service/memory/entries.py` |
| `server/service/heartbeat.py` | `server/service/lifecycle/heartbeat.py` |
| `server/service/heartbeat_control.py` | `server/service/lifecycle/heartbeat_control.py` |
| `server/service/auto_turn.py` | `server/service/lifecycle/auto_turn.py` |

### 新增

| 文件 | 说明 |
|---|---|
| `server/service/memory/__init__.py` | 重新导出 |
| `server/service/lifecycle/__init__.py` | 重新导出 |

### 修改

| 文件 | 改动 |
|---|---|
| `server/service/__init__.py` | 5 个导入路径更新 |
| `server/trigger/` 和 `server/__main__.py` 中的直接导入 | grep 找到后逐个更新路径 |

---

## 4. 验证

```bash
# 1. 导入检查
uv run --no-sync python -c "from server.service import read_memory_files, process_heartbeat_task"

# 2. import-linter 契约
uv run --no-sync lint-imports

# 3. 残留旧路径检查
grep -rn "from server.service.memory import\|from server.service.memory_entries\|from server.service.heartbeat import\|from server.service.heartbeat_control import\|from server.service.auto_turn import" server/ agent/ --include="*.py" 2>/dev/null | grep -v __pycache__
# 预期：零结果

# 4. 类型检查
uv run --no-sync basedpyright server/service/memory/ server/service/lifecycle/
```

---

## 5. 改后状态

| 位置 | 文件数 |
|---|---|
| 顶层 | 22（从 27 减少 5） |
| memory/ | 2 + __init__ |
| lifecycle/ | 3 + __init__ |
| 已有子目录（不变） | session(13) browser_manager(12) config(9) models(9) stream(9) skills(7) interrupt(5) effects(4) |

顶层 22 个剩余文件均为独立服务，无进一步分组空间。
