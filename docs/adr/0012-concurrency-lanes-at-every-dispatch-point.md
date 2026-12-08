# ADR-0012：所有派发点统一走并发 lane

- 日期：2026-12-09
- 状态：已采纳
- 决策者：项目维护者

## 背景

系统有多个并发来源：主回合、子 agent、后台记忆审阅、嵌套会话发送、定时任务。若各自用信号量或直接起协程，峰值时 LLM 与工具调用会打满网关限额、压垮本地模型守护进程，且失败时无法统一取消。需要一个全局可见、可观测、可限流的并发模型。

## 决策

`runtime/lane/lane_slot()` 在所有派发点统一充当门禁：MAIN（主回合）、SUBAGENT（子 agent）、BACKGROUND_REVIEW（记忆审阅）、NESTED（`sessions.send`）。SUBAGENT lane 还叠加 load gate，系统负载高时新 spawn 先进入 PENDING 而非立即运行；只有拿到 slot 才置 RUNNING 并打上 `started_at`。lane 槽位与子 agent 生命周期绑定，父失败级联 kill 时必须释放槽位。WASM 插件等新执行形式也归入 lane 预算，不能绕过并发控制。

## 后果

正面：并发上限集中可控，负载高时优雅降级（PENDING 排队）而非失败；可观测性与取消语义统一。负面：所有新派发路径都必须记得过 lane，漏接会形成“后门”；PENDING→RUNNING 的状态机需要 sweeper 兜底防止卡死；lane 过多会让调试时难以判断某任务究竟卡在哪一层。
