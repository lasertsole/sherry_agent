# 子计划：产品 `desktop` 工具面 CUA 评测题集与 runner

> **日期**: 2026-12-27
> **父计划**: `计划_办公与CUA评测题集_20261227.md` §五（补充：产品 desktop 工具面题集）
> **关联**: `wiki/desktop/README.zh.md`、`config/features/infra_side/desktop_agent.py`、`agent/tools/desktop/`、`evals/gaia/suite.py`（host-mode runner 模板）
> **目标**: 为产品侧 `desktop` 合并工具（截图/无障碍树/点击/拖拽/输入/按键）建立**专用评测题集 + 专用 runner**，直接测「模型通过 `desktop` 工具操作原生桌面应用」的能力，填补 `osworld`（TERMINAL-FIRST，不判 GUI getter）留下的空白。
> **工作量定性**: 新增 runner + 题集 + 判定钩子，明显大于父计划 §三/§四（只需按既有 schema 落盘题集），排在首批办公/CUA 开测之后。

---

## 一、为什么必须另立

| 维度 | `osworld` suite（父计划 §四） | 本子计划 |
| :--- | :--- | :--- |
| 驱动通道 | DockerBridge 终端，agent 走 `terminal` | 产品 `desktop` 工具，agent 走 12 个 CUA 动词 |
| GUI 判定 | 窗口状态/无障碍树等 GUI getter **UNJUDGED** | 以 `check_state` / 无障碍树 / `list_windows` / 目标应用产物为判定钩子 |
| 运行环境 | 任务 Ubuntu 容器（隔离） | **宿主机真实桌面**（用户可见，有副作用） |
| 现有 runner | 已实现 | 无，需新增 `evals/desktop_cua/` |

结论：两者测的是不同能力面，不能互相替代；本子计划独立设计 runner 与题集，避免把 `osworld` 的 terminal-first 结果误读成产品 CUA 得分。

---

## 二、被测工具面（对齐当前源码）

工具定义：`agent/tools/desktop/tools/desktop_merged.py::DESKTOP_ACTIONS`（12 个动作），元数据 `agent/tools/desktop/tools/_shared.py::MAIN_ONLY`（`main_only`、`concurrent_safe=False`、`delegation_pressure=exclude`，子代理永不继承），注册入口 `agent/tools/__init__.py::build_desktop_tools`。

| 动作 | 必填参数（`_REQUIRED`） | 类别 |
| :--- | :--- | :--- |
| `screenshot` | 无（可选 `region` / `scale`） | 观察 |
| `get_state` | `app` | 观察 |
| `list_apps` | 无 | 观察 |
| `list_windows` | `app` | 观察 |
| `check_state` | `app`, `index`（可选 `state_target`） | 观察/判定 |
| `click` | `index` 或 `x,y` | 状态变更 |
| `drag` | 起点/终点坐标 | 状态变更 |
| `type` | `text` | 状态变更 |
| `press_key` | `key` | 状态变更 |
| `scroll` | 方向/量 | 状态变更 |
| `focus_app` | `app` | 状态变更 |
| `set_value` | `app`, `index`, `value` | 状态变更 |

`_STATE_CHANGING` 为 `click/drag/type/press_key/scroll/focus_app/set_value`；开启 `SHERRY_DESKTOP_AUTO_SCREENSHOT=1` 时这些动作会附带一张新截图。

**配置开关**（`config/features/infra_side/desktop_agent.py`，均从 `.network` 注入）：

| 开关 | 默认 | 评测建议值 |
| :--- | :--- | :--- |
| `SHERRY_DESKTOP_AGENT_ENABLED` | `0` | `1`（必须） |
| `SHERRY_DESKTOP_REQUIRE_APPROVAL` | `1` | 评测用 `0`（否则会话首次调用挂起 HITL 审批卡，阻断自动化）；如需测审批流程另设一组用例 |
| `SHERRY_DESKTOP_ALLOW_PIXEL_FALLBACK` | `1` | 无 AT-SPI 的主机保留 `1` |
| `SHERRY_DESKTOP_BACKEND` | `""`（自动） | Linux 可固定 `linux` 或 `pixel` |
| `SHERRY_DESKTOP_AUTO_SCREENSHOT` | `0` | `1`（便于轨迹复核，注意 token 成本） |
| `SHERRY_DESKTOP_SCREENSHOT_SCALE` | `1.0`（代码内固定） | 需要降本时仅改配置代码，非 env |

数值边界：`state_max_elements=200`、`state_max_text_chars=140`、`op_timeout_s=8.0`、`click_delay_s=0.3`、`screenshot_max_bytes=8MiB`。

---

## 三、题集 schema（新增 `evals/desktop_cua/`）

数据目录沿用 `evals/shared/env_setup.py` 契约：`DESKTOP_CUA_DATA_DIR` → `SHERRY_EVAL_DATA_ROOT/desktop_cua` → `evals/results/desktop_cua/data`；文件支持 JSON 数组 / JSONL / `{"tasks": [...]}` 包装，优先名 `tasks.json` / `tasks.jsonl`。

每题字段：

```json
{
  "task_id": "desktop-cua-001",
  "app": "Notes",
  "instruction": "打开 Notes，新建一条标题为「周会纪要」的笔记并保存",
  "setup": {"launch": ["notes"], "seed_files": []},
  "verifier": {
    "kind": "check_state",
    "app": "Notes",
    "expect": {"state_contains": ["周会纪要"], "min_elements": 3}
  },
  "timeout_s": 300,
  "notes": "语义后端；pixel 后端标记为不可判"
}
```

`verifier.kind` 支持三类判定钩子（按可靠性排序）：

| `kind` | 判定依据 | 可靠性 |
| :--- | :--- | :--- |
| `artifact` | 目标应用写出的文件（路径 + 内容正则，如保存的 `.txt`/`.odt`） | 最高，与 OSWorld `vm_file_*` 同口径 |
| `check_state` | `desktop(action="check_state", app, index)` / `get_state` 的无障碍树节点文本或 `state_target` | 高，直接验 UI 状态 |
| `window_title` | `list_windows` / `list_apps` 中出现期望窗口标题 | 中，仅证明窗口存在 |

**题量与设计**：首批 15–20 题，按动词覆盖与难度分层：

| 组 | 题量 | 覆盖动作 | 样例方向 |
| :--- | :--- | :--- | :--- |
| 观察与定位 | 4 | `list_apps` / `list_windows` / `get_state` / `screenshot` | 找到目标窗口、读出指定元素编号 |
| 文本与表单 | 5 | `focus_app` / `click` / `type` / `set_value` / `press_key` | 在原生编辑器输入并保存、填表单 |
| 导航与布局 | 3 | `scroll` / `drag` / `click` | 滚动定位、拖拽移动窗口/元素 |
| 端到端小任务 | 5–8 | 组合上述动作 | 新建笔记并保存、改设置并核验、跨两个原生应用传递内容 |

每题标注 `backend_requirement`：`semantic`（需 AT-SPI/UIA/AXUI）或 `pixel_ok`（像素后端可判）；无语义后端的主机上 `semantic` 题应 SKIP/UNJUDGED，不得记为 pass。

---

## 四、runner 设计（新增 `evals/desktop_cua/suite.py`）

复用 host-mode runner 骨架，不重造执行引擎：

- 驱动层：`evals/coding_capability/suite.py` 的 `_seed_persona` / `init_agent` / `_drive` / `_failure_kind` / `_session_tokens`；参考 `evals/gaia/suite.py::_run` 的 session 隔离、workspace 注入、`EvalSandbox`、`pin_eval_budget` / `pin_eval_temperature` 与 `eval_report.json` 落盘结构。
- 环境注入：在 `init_agent()` 前设置 `SHERRY_DESKTOP_AGENT_ENABLED=1` 与 `SHERRY_DESKTOP_REQUIRE_APPROVAL=0`，确保 `build_desktop_tools` 注册且不被 HITL 挂起；`SANDBOX_POLICY=auto` 需放行为 desktop 工具（或评估是否豁免，见 §五风险）。
- 判定层：每题执行前由 `setup` 准备初始桌面状态（启动应用、放置 seed 文件）；执行后调用对应 `verifier.kind` 钩子判定，失败用 `_failure_kind` 归类（timeout / provider error / harness / unjudged），并区分「验证器未判」与「agent 失败」。
- 报告：`evals/results/desktop_cua/<run_id>/eval_report.json`，字段含 `task_id`、`backend`（实际生效后端）、`verified`、`failure_kind`、`tool_names`（统计 `desktop` 各动词调用次数）、`duration_s`、`tokens`、`screenshot_refs`；按「N of M」汇总，UNJUDGED 单列。
- CLI：`--dry-run`（只校验题集 schema 与判定钩子可达性，不操作桌面）、`--tasks ID,...`、`--batch`、`--timeout`、`--backend`。
- 注册到 `evals/evals.py::SUITES`：`"desktop_cua": "evals.desktop_cua.suite"`。

---

## 五、安全与隔离（最高优先级）

`desktop` 作用于**宿主机真实屏幕**，用户可见且会产生真实副作用，与容器化 suites 完全不同：

1. **专用环境**：只在专用测试机/VM 上跑，禁止在开发主力机或含敏感会话的桌面直接跑；跑前保存当前工作、关闭敏感窗口。
2. **审批开关**：默认 `SHERRY_DESKTOP_REQUIRE_APPROVAL=1` 会在会话首次调用挂起 HITL 卡；自动化评测设 `0` 属于**有意放开**，必须在报告中显式标注 `approval_disabled=true`，且仅限隔离环境。
3. **沙箱策略**：确认 `SANDBOX_POLICY=auto` 是否拦截 `desktop` 工具对真实屏幕/X11/AT-SPI 的访问；若拦截，需为评测显式放行并记录豁免理由，不放行则 suite 报告 SKIP。
4. **清理**：每题 `setup` 造成的窗口/文件在题后清理或重置快照，避免污染下一题；`teardown` 不误杀用户进程。
5. **权限**：Linux 需要 `pyatspi`（语义后端）或 `SHERRY_DESKTOP_ALLOW_PIXEL_FALLBACK=1`；macOS 需辅助功能与屏幕录制授权。

---

## 六、实施步骤与验收

1. 新增 `evals/desktop_cua/`（`__init__.py`、`suite.py`、`README.md`），注册到 `evals/evals.py::SUITES`。
2. 实现题集加载与 schema 校验（`load_dataset` + `verify` 字段校验），`--dry-run` 通过。
3. 实现三类判定钩子（`artifact` / `check_state` / `window_title`）与 `setup` 准备/清理逻辑。
4. 落盘首批 15–20 题到 `evals/results/desktop_cua/data/tasks.jsonl`（gitignore），正负例齐全。
5. 在专用主机上跑 `--dry-run`，再跑小批量（2–3 题）验证 `desktop` 工具注册、后端选择、判定与报告字段。
6. 全量跑并复核报告：N of M、各动词调用统计、UNJUDGED 单列、approval_disabled 标注。

**验收清单**：

- [ ] `evals/desktop_cua/suite.py` 注册进 `evals/evals.py`，`--dry-run` 0 错误；
- [ ] 题集 ≥15 题，覆盖 12 个动作中的观察/输入/导航/端到端四类，每题带 `verifier.kind` 与 `backend_requirement`；
- [ ] 三类判定钩子各有单测（含 fail-closed：未知 `kind` / 无语义后端不判 pass）；
- [ ] 报告含 `backend`、`approval_disabled`、`tool_names`、`failure_kind`，UNJUDGED 与 SKIP 单列；
- [ ] 专用环境实跑通过，文档门禁（`check_doc_links` / `check_doc_language` / `check_docs_parity`）与 `lint-imports` 全过。

## 八、落地状态（2026-12-31）

- 已新增 `evals/desktop_cua/`：`fixtures.py`（16 个内置题、schema、加载校验）、`verifiers.py`（artifact/check_state/window_title，fail-closed）、`suite.py`（dry-run/host runner、报告字段、批量与任务选择）、`fixture_app.py`（Tk pixel 夹具）、`fixture_gtk.py` / `fixture_win32.py` / `fixture_macos.py`（三平台 semantic 夹具）和 `README.md`；已注册 `evals/evals.py desktop_cua`。
- 环境搭建：`scripts/dev/desktop_cua_env.py` 支持 `smoke/smoke-semantic/start/status/stop`；`smoke` 在独立 Xvfb + openbox 上验证 pixel 链路，`smoke-semantic` 自动在 `dbus-run-session` 下验证 GTK + `pyatspi` semantic 链路。
- 视觉链路修复（2026-12-31）：DeepSeek 客户端会把 `role=tool` 的列表内容序列化为字符串；`ReasoningDeepSeekChat` 现将工具截图 `image_url` 提升到尾部 `user` 多模态消息，并补 `deepseek/deepseek-flash` 的 `supports_images=true` 声明。实测 `deepseek-flash` + `desktop_cua` pixel 任务 `desktop-type-save` 得到 `verified=1/1`（17.2s）。
- semantic 本机落地（2026-12-31，`403ad274`）：本机补齐 AT-SPI + Python 3.13 PyGObject，semantic 题按平台选择 `fixture_gtk.py`/`fixture_win32.py`/`fixture_macos.py`，全量 16 题 16/16 verified（225.9s，估算 `$0.1256`，0 unjudged）；无 AT-SPI 的主机仍按 `unjudged` fail-closed，环境命令见 `evals/desktop_cua/README.md`。
- host 隔离与任务文本（2026-12-31）：`desktop_cua_env.py` 改用最小 openbox 配置（空 root menu、无 launcher keybindings），内置 `desktop-e2e-two-window` 移除自证指令，prompt 禁止通过桌面打开终端/文件管理器；三平台 semantic fixture 与 MacBackend window-title 回退已补齐。

---

## 七、风险与依赖

| 风险 | 说明 | 处理 |
| :--- | :--- | :--- |
| 真实桌面副作用 | 用户可见、可能误操作 | 仅专用机/VM，跑前保存与关闭敏感窗口 |
| 语义后端缺失 | 无 AT-SPI/UIA/AXUI 时 `get_state`/`check_state` 返回可读错误 | `semantic` 题 UNJUDGED/SKIP，不记 pass |
| HITL 审批挂起 | 默认 `require_approval=1` | 评测设 `0` 并在报告标注 |
| 沙箱拦截 | `SANDBOX_POLICY=auto` 可能拦截真实屏幕访问 | 显式放行并记录豁免，否则 SKIP |
| 视觉 token 成本 | `auto_screenshot=1` 每步附图 | 按需关闭或调低 `screenshot_scale` |
| 与 OSWorld 口径混淆 | 两者测不同能力面 | 报告分别命名 `desktop_cua` 与 `osworld`，不合并排名 |
