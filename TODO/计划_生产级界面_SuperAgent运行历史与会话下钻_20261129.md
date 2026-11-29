# 生产级界面计划：Super-Agent 运行历史与会话下钻

- 日期：2026-11-29
- 分支：`dev`
- 目标模块：`client/app/pages/superagent/index.vue`、`client/app/pages/home/components/SubagentActivityPanel.vue`、`SubagentTrajectory.vue`、subagent store/composables
- 对应测试桩：`client/app/pages/__tests__/superagent-ui.stubs.test.ts`（本文测试编号 `SA-Uxx`）

## 0. 一句话结论

现状只有「进程监控 JSON + 任务元数据 + 事件轨迹日志」，**没有历史对话栏**，也**不能从 subagent 点进它的完整聊天**。本计划把 `/superagent` 升级为「可观测、可追溯、可干预」的运营台：`运行历史 → 单个 run → 该 run 的完整子会话聊天 + 轨迹 + 汇总 + steer`。

---

## 1. 目标与非目标

### 1.1 必须交付的用户价值

1. 用户在一处按时间倒序看到**所有 subagent run**，而不是只看到最近 20 条折叠列表。
2. 每个 run 行必须可识别：标签/任务、agent_id、role、depth、状态、开始/结束时间、耗时、父会话。
3. 点开一个 run，必须看到这个子代理自己的**有序完整聊天记录**（user/assistant/tool 消息），而不仅是事件摘要。
4. 轨迹（trajectory）和聊天（chat）是两种视图，不能互相冒充；用户能在一屏内切换。
5. 运行中的 run 可以 steer，但**结束后 steer 必须禁用且给出原因**。
6. 后端不可达、会话历史为空、run 已被清理，都要有明确文案，不能白屏或静默。

### 1.2 非目标

- 不改 side process（3082）的业务调度逻辑；`/superagent` 的 `/state` 仍是健康/负载/暂停面板。
- 不把 side process 的 thread/records 当作 subagent 会话源；会话真源是 Sherry 的 `child_session_key`。
- 不做用户自建 subagent 的 CRUD；本轮只做观测与下钻。

---

## 2. 信息架构与组件树

```
/superagent
├─ SuperAgentHeader                 # 健康、暂停、24h 活动、设置入口
├─ SuperAgentProcessTabs            # overview/source/trigger/eval/execution/settings（保留）
└─ SuperAgentRunConsole             # 新增：运营台主体
   ├─ RunHistoryRail                # 历史运行栏（左）
   │  ├─ RunFilterBar               # 状态/角色/关键词/时间范围
   │  └─ RunHistoryItem[]           # 倒序、分组、徽章、相对时间
   └─ RunDetailPane                 # 详情（右）
      ├─ RunDetailHeader            # run/task/状态/父子关系/时间
      ├─ RunDetailTabs              # chat | trajectory | summary | steer
      ├─ SubagentChatView           # 完整聊天（MessageBubble/ChatBox）
      ├─ SubagentTrajectory         # 现有事件账本
      ├─ RunSummaryView             # 现有 summary 字段
      └─ RunSteerView               # 现有 steer（仅运行中）
```

复用现有入口：工具栏 `TasksButton` 的 `endedRuns` 与 `SessionActivityPanel.openActivity(runId)` 必须复用同一个 `RunDetailPane`，不允许两套详情行为。

---

## 3. 数据来源与契约

| 数据 | 来源 | 前端落点 |
|---|---|---|
| run 列表 | `GET /subagents/runs?session_id=&scope=descendants|controller` + `WS /subagents/ws` | `stores/subagent.ts` `taskRuns/allTaskRuns` |
| run 详情 | `?run_id=`，同上 REST | `use-subagent-activity.ts` |
| 子会话 id | `SubagentRun.child_session_key`（形如 `agent:subagent:...`） | `run.childSessionKey` |
| 完整聊天 | `getHistory(childSessionKey)` → `GET /n_turns_history_messages` | 新增 `use-subagent-history.ts` |
| 事件轨迹 | `WS /sessions/trajectory/ws?session_id=<child>` + REST trajectory | `use-trajectory-stream.ts` |
| 结果/交付 | `completion.result_text`、`delivery.status` | `SubagentActivityPanel` summary |

**关键约束**：`child_session_key` 可能是带前缀的 key；调用历史接口前统一用 `normalizeSessionKey` 处理，UI 上仍展示原始 key 的后缀，避免用户看到不可读的 UUID 串。

---

## 4. 显示逻辑

### 4.1 历史栏排序与分组

- 主排序：`execution.started_at` 倒序；无 `started_at` 时用 `Date.now()` 兜底并标记「时间未知」。
- 次排序：`execution.ended_at` 倒序、`run_id` 字符串升序，保证同秒稳定。
- 运行中 run 永远置顶，分组标题「运行中 / 已结束 / 已清理」。
- 按 `agent_id` 聚合时，同 agent 的 run 连续排列；每组显示累计数与最近一次状态。
- 历史栏**不截断到 20 条**，默认虚拟滚动/分页 50 条，滚动到底再取下一页。

### 4.2 状态徽章

| 状态 | 文案（zh） | 颜色 | 可操作 |
|---|---|---|---|
| RUNNING / PENDING | 运行中 / 排队中 | 蓝 | 查看、steer、停止（若后端支持） |
| DONE + outcome OK | 已完成 | 绿 | 查看聊天/轨迹/汇总 |
| DONE + outcome ERROR | 失败 | 红 | 查看错误、复制 run id |
| CANCELLED | 已取消 | 灰 | 查看 |
| 记录缺失 | 已清理 | 灰 | 仅隐藏/删除本地 tab |

### 4.3 完整聊天视图

- 消息顺序：`turn_num` 升序、`id` 升序；流式未落库消息按 socket 到达顺序追加并标「实时」。
- 每条消息显示角色、说话人、时间；助手思考折叠在 `<details>` 内，默认收起。
- 工具消息以「工具调用/结果」紧凑行呈现，不伪装成 user/assistant 气泡。
- 空态：`该子会话还没有消息`; 错误态：`无法读取子会话历史（<原因>）` + 重试按钮。
- 4000 字以上的 `completion.result_text` 在 summary 中截断，但聊天正文不截断。

---

## 5. 交互逻辑

1. 打开 `/superagent`：先渲染本地 Dexie 缓存（若有），后台 `initTasks()` 刷新；加载中历史栏显示骨架，不遮住已有内容。
2. 点击 run 行：
   - URL 追加 `?runId=<id>`（可深链、可后退）；
   - 详情区切到 `chat`，自动调用 `getHistory(childSessionKey)`；
   - 如果同一 run 已打开，激活已有 tab，不重复请求。
3. 切换 tab：`chat` 与 `trajectory` 各自保留滚动位置；切回时不重新请求（除非收到 `subagent_ended` 或历史加载失败）。
4. steer：仅 `isRunning` 时可输入；提交后禁用输入框直到返回；成功 toast，失败保留文本并显示错误。
5. 从任务栏进入：复用 `openTab('subagentActivity', { runId })`，不再打开第二个详情实现。
6. 键盘：`↑/↓` 在历史项间移动，`Enter` 打开，`Esc` 关闭详情/清空筛选；焦点环绕在列表内。
7. 时间范围筛选和关键词筛选可组合；筛选后选中项不可见时自动选中第一条可见项，不留「看不见的选中」。

---

## 6. 必须让用户看到的信息

- 系统层：side process 健康/暂停状态、最近一次轮询时间、后端告警（不可达时）。
- 运行层：run 标签、任务原文（可折叠）、agent_id、role、depth、generation、状态、开始/结束、耗时、父会话、结果状态、投递状态、错误文本。
- 会话层：完整对话、角色、时间、思考、工具行、实时/历史标识。
- 状态层：加载中、空、错误、重试、失败原因；不允许「一直转圈」或「空白页」。

---

## 7. 状态机

```
boot → loading(cache) → ready
                     └→ error(显示缓存 + 重试)
ready ─select(run)→ detailLoading → detailReady
                                  └→ detailError(重试)
detailReady ─steer(success)→ detailReady(合并 run)
detailReady ─subagent_ended→ detailReady(刷新 summary，不重建聊天 DOM)
任意态 ─route leave→ dispose WS / 清 selectedRunId
```

---

## 8. 可达性、i18n 与主题

- 所有列表项是 `<button>` 或带 `role="option"`/`aria-selected`，支持键盘导航。
- 状态徽章用文字 + 颜色，不只靠颜色；红色仅表示失败，避免与暗色主题红底事故混淆。
- 新增文案进 `zh.json` / `en.json` 的 `superagent.runConsole.*`，不得以硬编码中文上线。
- 暗色模式沿用全局 token，不新增全局 `.dark { background-color }` 规则。

---

## 9. 边界与异常

| 场景 | 行为 |
|---|---|
| `/superagent` 3082 不可达 | 顶部告警 + 保留上一次 `/state`；run 历史仍可用（数据来自 8080） |
| `child_session_key` 为空 | 隐藏聊天 tab，提示「该运行没有关联子会话」 |
| 历史接口 404 | 显示「会话已清理」，提供「只看轨迹」入口 |
| run 被 DELETE | 从列表移除；若正打开则关闭详情并 toast |
| WS 重连 | `ready` 帧做全量合并，不追加重复 run |
| 同秒多条 run | 用 `run_id` 作为稳定次序 |

---

## 10. 验收标准与测试矩阵

| 编号 | 断言 | 类型 |
|---|---|---|
| SA-U01 | `orderedRuns` 按 `started_at` 倒序，运行中置顶，同秒稳定 | vitest |
| SA-U02 | 按 `agent_id` 分组后，每组内仍按时间倒序 | vitest |
| SA-U03 | 选择 run 后调用 `getHistory(child_session_key)` 且规范化 key | vitest |
| SA-U04 | 历史消息按 `turn_num/id` 排序，工具行不与用户气泡混排 | vitest |
| SA-U05 | 空历史 / 接口失败分别显示 `superagent.chatEmpty` / `chatError` | vitest |
| SA-U06 | 已结束 run 的 steer 输入和按钮都禁用 | vitest（已有） |
| SA-U07 | `openTab('subagentActivity', {runId})` 与详情选择共用同一 run 状态 | vitest |
| SA-U08 | 路由 `?runId=` 深链能恢复选中项 | vitest todo（页面路由未接） |
| SA-U09 | Webdriver e2e：spawn run → 历史栏出现 → 点开看到 user/assistant 消息 | e2e todo |

测试桩文件：`client/app/pages/__tests__/superagent-ui.stubs.test.ts`。可执行用例必须为真断言；尚未落地的 UI 用 `it.todo` 并写明对应计划章节，不允许用 `it.skip` 静默掩盖。

---

## 11. 实施阶段

1. **P0 数据层**：`use-subagent-history.ts`（排序、分组、历史加载、错误态）+ 单测（SA-U01~U05）。
2. **P1 组件层**：`RunHistoryRail` + `RunDetailPane` 的 chat tab，复用 `MessageBubble`。
3. **P2 接线**：`/superagent` 页面、`TasksButton`、`SessionActivityPanel` 统一入口；URL 深链。
4. **P3 打磨**：虚拟滚动、键盘导航、i18n、e2e。

## 12. 风险

- `getHistory` 在 Tauri 下走 native `session_history`，浏览器下走 REST；两者返回结构必须统一后再渲染。
- `allTaskRuns` 可能含跨会话 run；运营台需明确「全局」语义，避免用户误以为是当前会话。
- side process 的 `/state` 与 subagent run 不是同一数据源，界面必须分区展示，不能混成一个列表。
