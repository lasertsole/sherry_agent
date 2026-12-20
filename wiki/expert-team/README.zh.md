# 专家团模式

[English](README.md) | 中文 | [日本語](README.ja.md) | [한국어](README.ko.md)

专家团模式是 Sherry 的第二种产品模式：你与主持人对话，主持人分解请求并派工给注册的专家，每个专家都是完整底座的 Sherry agent。主持人负责协调与综合，专家负责干活。

## 为什么需要团队

单个主 agent 只有一个模型、一种人格。团队引入协调者，可把一个请求分派给多个专家——各有自己的人格、模型、技能与 MCP server——再合并结果。价值在于分工，以及跨专家复用既有 TaskFlow 证据门。

Mode 1（直接对话）不变：只有显式绑定到团队后，会话才获得主持人人格。

## 架构

三层，全部对既有 agent 增量：

```
用户 -> 主持人会话（经 TEAM_HOST_PROMPT 注入协调人格）
     -> 主持人 TaskFlow（step 携带 expert=名称）
     -> taskflow_dispatch -> _resolve_expert -> 专家子 agent
     -> wait_all -> resume -> finish -> 主持人综合
```

专家注册库（`APP_HOME/experts/*.json`）是唯一事实来源；团队按名字引用专家，一个定义服务多个团队。

## 生命周期

1. 通过把会话绑定到团队创建团队会话。
2. 用户请求进入主持人会话，其系统提示带协调人格覆盖层。
3. 主持人创建 TaskFlow，每个 step 从花名册指定一个 `expert`。
4. `taskflow_dispatch` 解析每个专家的人格/技能/模型/超时/轮次并 spawn 子 agent（SUBAGENT lane，并行）。
5. `taskflow_wait_all` 阻塞等待所有 step 完成；主持人带结果 resume 并 finish（证据门 + 单层 PTC/LDW 编译）。
6. 主持人综合出单一回答。

## 主持人人格

主持人是带协调人格的完整底座 agent——它不做成员的工作。人格是 opt-in：`team_host_context()` 解析 `DEFAULT_HOST_PROMPT`（或团队自定义 host 字符串），`bind_team_session()` 把它写入会话的 `TEAM_HOST_PROMPT` 状态键并失效提示缓存。没有该键的会话逐字节等同于 Mode 1 提示。

## 专家与团队

专家是持久实体（`ExpertConfig`）：人格提示、模型、思考级别、功能角色、深度、技能、MCP server、工具 allow-list、step 超时与轮次上限。团队是花名册（`TeamConfig`）：host 字符串、成员专家名、reusable 标志。每个专家的 `team_count` 由所有团队统计得出，用于库 UI 并阻止误删被引用专家。

## 两层 TaskFlow 决策

按计划的 Kill criteria，**未实现**两层 TaskFlow（团队 flow + 专家内部 flow）。TaskFlow 工具上的 `main_only` 标记是不可覆盖的安全门：防止提权（memory/skill_manage/sessions_kill）并保持 spawn 深度硬上限不可破。让子 agent 建嵌套 flow 会使其管理共享 flow 状态，带来无限递归 / lane 耗尽风险。交付形态是单层：主持人持有 flow，专家是单步子 agent，由 CompletionJudge 判定完成。现有测试锁定"TaskFlow 工具对所有子 agent 不可见"这一不变量。仅在有不共享主 agent 寄存器的沙箱化 flow 状态后才重新评估。

## 会话绑定

`POST /teams/session {session_id, team}` 绑定；`GET /teams/session?session_id=…` 读取；`DELETE /teams/session` 解绑。绑定从下一轮起应用主持人人格；解绑使会话回到普通 Mode 1。主持人通过既有 TaskFlow 工具派工——没有新的派发协议。

## API

`GET|POST /experts`、`PUT|DELETE /experts/:name`、`GET /experts/one`；`GET|POST /teams`、`PUT|DELETE /teams/:name`、`GET /teams/one`、`GET /teams/host-context`。客户端 store 采用 live-first + fail-open mock 回退，因此没有可达后端的打包客户端仍能使用专家库。

## 配置

`EXPERTS_DIR = APP_HOME/experts` 与 `TEAMS_DIR = APP_HOME/teams` 懒创建。主持人人格是持久寄存器中的 per-session 状态键（`team_id`、`team_host_prompt`），重启后保留，解绑时清除。无数据库迁移：团队/专家数据是 JSON，step 的 `expert` 字段在 TaskFlow 状态 blob 中。

## 测试与门禁

后端：`tests/agent/tools/test_expert_registry.py`、`test_team_registry.py`、`tests/server/trigger/http/test_expert_team_api.py`、`tests/workspace/test_team_host_prompt.py`。前端：team store、列表/编辑面板与 locale 套件。全量回归、docs 门禁与 packaged E2E 必须保持全绿；Mode 1 与 TaskFlow/subagent 套件必须不变。
