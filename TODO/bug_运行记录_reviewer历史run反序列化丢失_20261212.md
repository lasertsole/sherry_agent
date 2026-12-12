# 运行记录排查：历史 `reviewer` 子代理 run 反序列化失败并被静默删除

- 日期：2026-12-12
- 类型：运行时 bug（数据兼容性回归，**非计划**）——按约定只记现象与证据链，不写成执行计划
- 结论：确认存在。0 条 ERROR 日志掩盖了一个静默数据丢失：删掉 `reviewer` 角色枚举后，历史 run 记录读不回来，随后被全量写回当作「已不存在」永久删除。

## 1. 现象（来自运行记录）

本次应用后端进程 PID 897，日志：
`~/.local/share/com.ema-ai.agent/logs/output/json/json_2026-12-12_897.log`

- 级别分布：`DEBUG 1926 / INFO 35 / WARNING 25 / ERROR 0`。
- 启动阶段 20:57:38 集中出现 **17 条**相同 WARNING：

```
server.service...store_sqlite:147  Failed to deserialize run <uuid>:
1 validation error for SubagentRunRecord
functional_role
  Input should be 'general', 'researcher', 'executor' or 'librarian'
    [type=enum, input_value='reviewer', input_type=str]
```

- 受影响的 run_id（前 8 位）：`183cd477 52fd8c62 3b16e290 73842b42 b2b3179f 715c350d 3a704428 0a8d0c22 94319db6 ec4dd59a 3754c582 e6ce5707 1bdc6c02 c338a7b5 9948d492`（共 17 条，日志行 4–18）。

## 2. 证据链

**① 角色枚举已被删除（代码真值）**
`agent/tools/subagent/types/functional_role.py`：`FunctionalRole` 只有 `GENERAL / RESEARCHER / EXECUTOR / LIBRARIAN`——`REVIEWER` 在「清理 reviewer 角色」计划中被移除。

**② 持久化模型把该枚举设为必填校验字段**
`agent/tools/subagent/types/registry.py:139`：
```python
functional_role: FunctionalRole = FunctionalRole.GENERAL
```
旧数据里 `functional_role="reviewer"` 的 JSON 过不了 `model_validate_json`。

**③ 反序列化失败被「跳过」而非迁移**
`agent/tools/subagent/registry/store_sqlite.py:135-148`：
```python
try:
    runs[run_id] = _deserialize_run(data)
except Exception as e:
    logger.warning("Failed to deserialize run {}: {}", run_id, e)
```
失败记录不进 `runs` 字典，只打一条 WARNING。

**④ 全量写回会删除「不在内存快照里」的行**
`agent/tools/subagent/registry/store_sqlite.py:109-131`：
```python
DELETE FROM subagent_runs WHERE run_id NOT IN (<snapshot ids>)
```
调用链：`state.py:42 persist_runs_to_disk()` → `save_runs_to_sqlite(memory.snapshot())`。启动时 `restore_runs_from_disk()` 载入（③ 已丢 reviewer），之后任何一次 `persist_runs_to_disk()` 都会把这 17 行从 SQLite **永久删除**。

**⑤ 事故已经发生（数据库前后对比）**
- 20:57:38 日志：17 条 reviewer run 反序列化失败。
- 23:03 复查 `~/.local/share/com.ema-ai.agent/src/data/registry.db` 的 `subagent_runs` 表：56 行，角色分布 `general=41 / executor=13 / researcher=2`，**reviewer 已全部消失**——与 ④ 的 delete-absent 行为一致，说明这 17 条历史记录已被静默抹除。
- 期间没有 ERROR 级日志，`error_2026-12-12_897.log` 为 0 字节，用户无任何可见提示。

**⑥ 无迁移 / 无兼容 / 无测试**
`agent/tools/subagent/registry/` 全目录 grep `reviewer` 零命中；`tests/agent/tools/subagent/test_store_sqlite.py` 未覆盖「旧枚举值记录的读取」。角色清理计划改的是生产代码与测试断言，没有为已落盘的旧数据写迁移或降级映射。

## 3. 影响

- 用户历史子代理 run 记录（17 条）在升级后首次写回时静默丢失，无法从 UI/API 恢复。
- 任何未来的枚举值删除（改角色名、合并角色）都会重演同样的静默数据丢失。
- 日志只有 WARNING、error 日志为空，监控/告警不会发现。
- 影响范围：所有从「含 reviewer 记录的旧版本」升级到「清理 reviewer 后版本」的本地库；新库无影响。

## 4. 修复方向（已按第 7 节实施）

最小且安全：`_deserialize_run` 对「仅 `functional_role` 字段校验失败」的旧行剥掉该字段重试，让模型默认 `general` 生效；降级后的记录进入内存快照，全量写回时正常保留而不是删除；加回归测试覆盖「旧角色 JSON 能被读入且不被 delete-absent 抹掉」。不在生产代码里保留已删除角色名，未来删除其它枚举值同样自动回退。可选：启动时一次性迁移写回 DB（未做，首次全量写回会自然完成）。

## 5. 用 App 重启验证（2026-12-12 23:09，旧记录已删后）

用户清掉旧 reviewer 记录后要求「用 sherry app 试试」。停掉旧后端 PID 897，用同一命令重启得新 PID 519（新日志 `json_2026-12-12_519.log`）：

- 级别分布：`DEBUG 16 / INFO 34 / WARNING 9 / ERROR 0`；
- **reviewer 反序列化 WARNING：0 条**（旧日志 897 启动时有 17 条）——证明确实由历史 `reviewer` 落盘数据触发，数据清掉后干净启动不再复现；
- 后端 `/health` 返回 ok，前端 WS 自动刷新 token 重连（`WebSocket connection established: session_id=default`），ping/pong 心跳正常；
- 重启瞬间的 `invalid token` WS 拒绝是前端持有旧 token 的短暂瞬态，约 5 秒后自愈，非 bug。

结论：bug 的触发条件（旧 reviewer 数据）已随用户清库消失；当时**代码层面的降级/迁移仍未做**，若将来恢复含 reviewer 的旧库或再次删除枚举值，同样会静默丢数据。该代码层问题已按第 7 节修复。

## 6. 其它 WARNING（已核对，非 bug / 已知限制）

| WARNING | 判定 |
|---|---|
| `SkillScanner enabled but no backend` | 打包版缺 skillspector，设计上的降级 |
| `SANDBOX_POLICY=auto with no available backend ... UNSANDBOXED` | 本机无 bwrap/沙箱后端，环境限制（非代码 bug） |
| `sweeper: [Errno 1] Operation not permitted: .../sherry-backend` | 与之前确认的 PyInstaller 自派生被沙箱拦截同源，环境限制 |
| `gateway auth: refusing WebSocket handshake (missing token)` ×2 | 无 token 的 WS 探活被正确拒绝，安全行为 |
| `WS frame for another session dropped: socket_session=default, frame_session=anon-clef-...` ×2 | 旧 anon-clef 会话残留 socket 发帧，被正确丢弃；属预期防护 |
| `QQ app_id and secret not configured` | 未配置渠道，正常关闭 |

## 7. 修复实施（2026-12-12）

- 修复落点：`agent/tools/subagent/registry/store_sqlite.py::_deserialize_run()`；模型层 `FunctionalRole` / `SubagentRunRecord` 不再改动，生产代码不保留任何已删除角色名。
- 口径：**不映射到 librarian**。仅当 Pydantic 的全部校验错误都落在 `functional_role` 字段时，剥掉该字段重试一次，按模型默认 `general` 恢复；其它字段损坏仍照旧 WARNING + 跳过，避免掩盖真实故障。新输入的模型校验保持严格，兼容只发生在持久化读取层。
- 效果：旧行进入内存快照，后续 `save_runs_to_sqlite()` 的 delete-absent 会正常写回，不再误删；重序列化不会带出旧值。
- 回归测试（`tests/agent/tools/subagent/test_store_sqlite.py` 新增 4 项）：
  1. 旧角色值在 store 反序列化层回退 `general`；
  2. 模型层直接校验仍拒绝旧值（兼容只在持久化层）；
  3. 其它字段损坏仍抛 `ValidationError`，不会被误当旧角色吞掉；
  4. DB 中旧行 load → save 后仍在，且 role 写回 `general`。
- 验证：相关 pytest `28 passed`；改动文件 `ruff check` 全过、`basedpyright` 0 error / 0 warning。
- 未做：启动即迁移写回 DB（首次全量写回自然完成）；未重启本地后端/App（用户已终止相关后台进程）。

---

### 附：本次排查方法（可复现）

```bash
J=~/.local/share/com.ema-ai.agent/logs/output/json/json_2026-12-12_897.log
# 用 python 读 record.level.name 统计（loguru JSON 结构），不要 grep 文本里的关键词
```
