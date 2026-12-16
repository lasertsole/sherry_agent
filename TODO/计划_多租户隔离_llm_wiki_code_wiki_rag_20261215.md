# 计划：llm_wiki / code_wiki / rag 多租户隔离

- 日期：2026-12-15
- 动因：三个知识库都涉及私有数据（用户文档、代码、摄取的 PDF/图像），必须按租户隔离，不能靠“一个进程恰好只服务一个租户”的隐式假设
- 范围：`skills/builtin/llm_wiki/`、`skills/builtin/code_wiki/`、`skills/builtin/core/multimodal_rag/`、`agent/tools/code_intel/`、`runtime/session/`、`fleet/`
- 直接实现判定：路径/参数机械改 + 复用 fleet 现有租户解析；不依赖新模型/外部服务

## 现状隔离模型（已核对）

| 子系统 | 存储路径 | 作用域 | 隔离方式 |
| --- | --- | --- | --- |
| llm_wiki | `APP_HOME/wikis/llm-wiki/`（`llm_wiki/scripts/core.py:47 get_wiki_path`） | 进程全局 | 仅靠 fleet cell 的 `SHERRY_HOME`→`APP_HOME` 按租户分目录 |
| code_wiki | `APP_HOME/wikis/code-wiki/<repo>/`（`code_wiki/scripts/core.py:31`、`:65 get_repo_wiki_path`） | 进程全局 + 按 repo | 同上 |
| rag | `working_dir = SRC_DIR/rag/store`（`graph_rag/core.py:208`），类别仅做 namespace 前缀 `f"{workspace}:GraphDB"`（`operate.py:1032`） | 进程全局，共享 SNKV 库 + namespace 分隔 | 同上 + namespace 逻辑隔离 |
| code_intel | `<root>/.sherry/codeintel/index.db`（`roots.py:20 index_db_for_root`） | 按项目根 | 已按项目隔离（比租户更细） |

fleet 侧：每租户一个 cell 进程，`manager.py:144` 写 `SHERRY_HOME`→`APP_HOME`，`ingress._active_tenant` 在请求层解析租户 cookie。**跨租户文件隔离在 fleet 部署下已成立**。

## 隐私缺口（为什么还要做）

1. **agent 运行时无租户身份**：`runtime/session/state_keys.py` 没有 `TENANT_ID`；技能只看进程级 `APP_HOME`。非 fleet 部署、共享进程、测试、或未来一个进程服务多租户时，三个 KB 立刻混租户数据。
2. **技能不显式校验租户**：路径解析没有 `tenant` 参数，无法在函数边界拒绝跨租户读写；完全依赖文件系统不串。
3. **rag 共享 working_dir + namespace 隔离**：所有类别塞进一个 SNKV 库，namespace 前缀是唯一隔离；namespace 处理一处 bug 就跨类别/跨租户泄漏。比 llm/code_wiki 的目录隔离弱。
4. **cell 内多用户共享**：fleet 设计是“同租户多用户共享 memory/skills”（`fleet/ingress.py` 注释），所以租户是信任边界，用户级隐私不是默认。若要用户级私有 KB，需另加 `owner` 维度。
5. **无审计**：谁在哪个租户索引/查询了什么，无记录。
6. **code_wiki 输出全局**：`wikis/code-wiki/<repo>/` 在 cell 内共享；若某 repo 是某用户私有项目，其代码 wiki 对同租户其他人可见。

## 设计决策（先定，再实现）

- **隔离单元 = 租户（tenant）**。租户是信任边界（与 fleet 一致）。用户级（owner）作为**可选**第二维度，默认不开（同租户共享）。
- **存储 = 独立目录/独立库，不用 namespace 共享库**。rag 改 per-tenant working_dir，不再共享 `SRC_DIR/rag/store` + namespace。
- **租户身份来源**：`SHERRY_TENANT` 环境变量（fleet cell 启动时写入，与 `SHERRY_HOME` 同级）→ 会话创建时落到 `StateKey.TENANT_ID` → 技能按 `session_id` 读。非 fleet 单租户部署默认 `default`。
- **强制点在函数边界**：每个公开 API 接 `tenant`（或从 session 解析），路径拼 `<tenant>`；跨租户路径越界 raise，不静默回退。
- **不破坏 fleet**：fleet cell 已有 `SHERRY_HOME`；新增 `SHERRY_TENANT` 只是把“隐式进程隔离”变成“显式参数隔离”，路径仍在 cell 的 APP_HOME 内。

## 强化项清单

| # | 项 | 位置 | 改法 | 直接实现 | 工作量 |
| --- | --- | --- | --- | --- | --- |
| T1 | 租户身份进运行时 | `runtime/session/state_keys.py`（加 `TENANT_ID`）、`runtime/session/` 新 `tenant.py` 解析器 | `SHERRY_TENANT` env → 会话创建落 `StateKey.TENANT_ID`；`session_tenant(session_id)` 读 | ✅ | 中 |
| T2 | llm_wiki 租户化路径 | `llm_wiki/scripts/core.py:47 get_wiki_path` | `get_wiki_path(tenant: str \| None = None)` → `APP_HOME/wikis/llm-wiki/<tenant or "default">/`；透参到 init/save/search/lint/graph（多数已接 `wiki_root`） | ✅ | 小 |
| T3 | code_wiki 租户化路径 | `code_wiki/scripts/core.py:31/65` | `get_wiki_path(tenant=)`、`get_repo_wiki_path(repo_name, tenant=)` → `wikis/code-wiki/<tenant>/<repo>/` | ✅ | 小 |
| T4 | rag per-tenant working_dir | `graph_rag/core.py:162 get_rag_anything`、`:208 working_dir` | `get_rag_anything(tenant=, category=)` → `SRC_DIR/rag/<tenant>/<category>/store`；`rag_index.py:47/63` 透参；不再共享 `SRC_DIR/rag/store` | ✅ | 中 |
| T5 | 租户校验门禁 | 新 `agent/tools/pub_base/tenant_scope.py` | `require_tenant(tenant)` 校验非空 + 合法（`_TENANT_RE`，复用 `fleet/manager.py:41`）；跨租户路径越界 raise | ✅ | 小 |
| T6 | 路径越界防护 | `agent/tools/pub_base/path_utils.py resolve_workspace_path` 模式 | 三个 KB 的写入路径必须落在 `<kind>/<tenant>/` 内，复用现有 containment 校验 | ✅ | 小 |
| T7 | 审计日志 | save_source/save_binary_source/export_wiki_from_index/index/query | 记录 `(tenant, owner?, session_id, action, target)` 到 `log.md`/轨迹 | ✅ | 小 |
| T8 | fleet 写 SHERRY_TENANT | `fleet/manager.py:144` env 块 | cell 启动 env 加 `SHERRY_TENANT=<tenant_id>`（与 `SHERRY_HOME` 同级） | ✅ | 小 |
| T9 | 默认值与迁移 | `get_*_path` | 无 `SHERRY_TENANT` 且无 fleet → `tenant="default"`；老 `wikis/llm-wiki/` 内容可选迁移到 `wikis/llm-wiki/default/`（一次性脚本，不强制） | ✅ | 小 |
| T10 | 用户级 owner 维度（可选） | `get_*_path(tenant, owner=None)` | owner 非空时 `wikis/<kind>/<tenant>/<owner>/`；默认 None=同租户共享 | ⚠️ 部分（需决策是否启用） | 中 |
| T11 | rag 跨租户查询禁止 | `rag_query.py query`、`graph_rag` aquery | 查询时强制 `tenant` 来自 session，不允许裸调 `query(question)` 不带 tenant（CLI 例外，显式 `--tenant`） | ✅ | 小 |
| T12 | code_intel 租户化（可选） | `roots.py:20` | 已按项目根隔离；若要按租户集中存放，`<APP_HOME>/.codeintel/<tenant>/<project>/`，但破坏现有 per-project 就近存储——默认不动 | ❌（现状已足够） | — |
| T13 | 访问控制 ACL（细粒度） | 新 ACL 层 | 每页/每库带 `owner`/`visibility`，非 owner 拒读 | ❌（需设计） | 大 |
| T14 | 加密静态数据 | 存储层 | SQLite/文件加密 | ❌（需设计 + KMS） | 大 |

## 可直接实现子集（T1–T9、T11）

共同点：路径加 `tenant` 段 + 运行时落 `TENANT_ID` + fleet 写 env + 越界校验 + 审计。不动图算法、不引入 ACL/加密。

### T1 租户身份进运行时
- `runtime/session/state_keys.py` 加 `TENANT_ID = "tenant_id"`
- 新 `runtime/session/tenant.py`：`resolve_tenant() -> str` 读 `SHERRY_TENANT` env，无则 `"default"`；`session_tenant(session_id)` 读会话寄存器，无则回退 `resolve_tenant()`
- 会话创建（`server/service/` 会话工厂）把 `resolve_tenant()` 写入 `StateKey.TENANT_ID`
- 测试：`test_resolve_tenant_from_env`、`test_session_tenant_falls_back_default`、`test_tenant_format_validated`

### T2 llm_wiki 租户化
- `llm_wiki/scripts/core.py:47` `get_wiki_path(tenant=None)`：None→`resolve_tenant()`；返回 `APP_HOME/wikis/llm-wiki/<tenant>/`
- `init_wiki`（117）、`save_source`/`save_binary_source`（ingest.py:21/343）、`search_wiki`（search.py:58）、`lint_wiki`（search.py:140）、`build_wiki_graph`（graph.py:307）全部透 `tenant`（或 `wiki_root`）
- 测试：`test_llm_wiki_path_per_tenant`、`test_tenant_isolation_no_cross_read`

### T3 code_wiki 租户化
- `code_wiki/scripts/core.py:31` `get_wiki_path(tenant=None)`、`:65` `get_repo_wiki_path(repo_name, tenant=None)` → `wikis/code-wiki/<tenant>/<repo>/`
- `export_wiki_from_index`（916）透 `tenant`
- 测试：`test_code_wiki_path_per_tenant`

### T4 rag per-tenant working_dir
- `graph_rag/core.py:162` `get_rag_anything(parser=, parse_method=, tenant=None, category=None)`
- `:208` `working_dir = (SRC_DIR / "rag" / tenant_or_default / category_or_"default" / "store")`
- `rag_index.py:47/63` `folder_index/file_index(..., tenant, category)`
- `rag_query.py query(question, tenant=None)`：None→`resolve_tenant()`；CLI 加 `--tenant`
- 迁移：旧 `SRC_DIR/rag/store` 内容归到 `SRC_DIR/rag/default/default/store`（一次性脚本，可选）
- 测试：`test_rag_working_dir_per_tenant`、`test_rag_no_cross_tenant_query`

### T5 + T6 校验与越界防护
- 新 `agent/tools/pub_base/tenant_scope.py`：`validate_tenant(tenant)` 用 `fleet/manager.py:41 _TENANT_RE`；`scoped_path(kind, tenant, *parts)` 返回路径并校验结果在 `<APP_HOME>/wikis/<kind>/<tenant>/` 内（复用 `path_utils.resolve_within`）
- 三个 KB 的写入函数走 `scoped_path`
- 测试：`test_validate_tenant_rejects_bad`、`test_scoped_path_rejects_traversal`

### T7 审计
- save_source/save_binary_source/export_wiki_from_index/rag index/rag query 末尾记 `(tenant, session_id, action, target)`：llm_wiki/code_wiki 写各自 `log.md`；rag 写轨迹（`server/service/stream/trajectory.py`）或 `SRC_DIR/rag/<tenant>/<category>/audit.log`
- 测试：`test_audit_entry_recorded`

### T8 fleet 写 SHERRY_TENANT
- `fleet/manager.py:144` env 块加 `"SHERRY_TENANT": tenant_id`
- `fleet/container_manager.py` 容器 env 同步加
- 测试：扩 `tests/fleet/`——`test_cell_env_has_tenant`

### T9 默认与迁移
- 无 `SHERRY_TENANT` → `"default"`；`scripts/maintenance/migrate_wiki_tenant.py`（可选）把旧 `wikis/llm-wiki/`、`wikis/code-wiki/`、`SRC_DIR/rag/store` 搬到 `default/` 子目录
- 测试：`test_migrate_idempotent`

### T11 裸调禁止
- `rag_query.query`、`llm_wiki.search_wiki`、`code_wiki.export_wiki_from_index` 在进程内被工具调用时要求 `tenant`（从 `session_tenant`）；CLI 入口显式 `--tenant`（默认 `default`）；缺失 raise `TenantMissingError`
- 测试：`test_query_without_tenant_raises`

## 不能直接实现（需决策/大改）
- T10 用户级 owner：是否启用用户级私有 KB 是产品决策；启用后 ACL/可见性 UI 跟着来
- T13 ACL 细粒度：每页 `owner/visibility` + 非.owner 拒读，需设计标注与 UI
- T14 静态加密：需 KMS/密钥管理设计
- T12 code_intel 租户化：现状 per-project 已足够，集中化反而破坏就近存储，不动

## 顺序与依赖
```text
T1（运行时 tenant）─→ T5/T6（校验/越界）─┐
T8（fleet env）─→ T1                      │
T2/T3/T4（三库路径租户化）─→ T7（审计）─→ T11（裸调禁止）
T9（迁移）最后，可选
```
建议批次：
1. 第一批：T1 + T8 + T5/T6（身份 + env + 校验底座）
2. 第二批：T2 + T3 + T4（三库路径租户化）
3. 第三批：T7 + T11（审计 + 强制）
4. T9 迁移按需

## 端到端验收
1. 两个租户 `tenantA`/`tenantB` 在同一进程：`get_wiki_path("tenantA")` ≠ `get_wiki_path("tenantB")`，互不可见
2. rag `get_rag_anything(tenant="A", category="docs")` 的 working_dir 与 tenant B 完全不同目录；A 索引的文档 B 查询召回为空
3. `SHERRY_TENANT=A` 进程内会话 `session_tenant(sid)` 返回 `A`
4. fleet `cell create` 启动的 cell 进程 env 含 `SHERRY_TENANT`
5. 任何 KB 写入路径越界（`../` 跨租户）被 `scoped_path` 拒绝
6. 索引/查询动作在审计日志留 `(tenant, session_id, action, target)`
7. 裸调 `query(question)` 不带 tenant raise；CLI `--tenant default` 可跑
8. 三个子系统现有测试（`tests/skills/builtin/llm_wiki`、`tests/skills/builtin/code_wiki`、`evals/graph_rag`）在 `tenant="default"` 下全绿（向后兼容）

## 风险与回滚
- **向后兼容**：所有 `tenant=None` 默认回退 `"default"`，现有测试与单租户部署行为不变
- **fleet 已隔离的重复**：fleet cell 已按 `SHERRY_HOME` 隔离；新增 `SHERRY_TENANT` 是显式化，不改变文件物理位置（仍在 cell APP_HOME 内），零迁移压力
- **rag 迁移**：旧共享 `SRC_DIR/rag/store` 的数据需搬到 `default/default/store`；提供 `migrate_wiki_tenant.py`，可选、幂等、不强制
- **namespace 弱隔离退役**：per-tenant working_dir 后，`{workspace}:GraphDB` namespace 仍保留但不再是唯一隔离层；双重隔离，不削弱
- **性能**：per-tenant SNKV 库数量增加（每租户×类别一个）；小租户量无影响，大规模需评估存储层（现状 SQLite 文件，可接受）
- **裸调破坏脚本**：CLI 显式 `--tenant` 兜底；SKILL.md 示例更新为带 tenant
