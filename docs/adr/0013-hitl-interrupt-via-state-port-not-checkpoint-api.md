# ADR-0013：HITL 中断经 state_port 读取，不直连检查点 API

- 日期：2026-12-09
- 状态：已采纳
- 决策者：项目维护者

## 背景

HITL（人在回路）会中断 agent 回合，把待确认的工具调用挂起，用户响应后续答。server 需要读取实时消息列表与 pending 中断，并在必要时修补被中断的回合。此前若让 server 直接调用 LangGraph 检查点 API，会把图框架的存储格式泄漏到服务层，且容易在中断态下写出不一致的 transcript。

## 决策

引入 `agent/state_port.py` 作为 transcript 端口：server 只通过该端口读取实时消息列表与 pending HITL 中断，并通过它修补被中断的回合；server 永不直接调用检查点 API。端口封装了检查点键、命名空间、中断状态的细节，续答走 `server/service/resumable_breakpoint.py` 的状态机，中断原因等以 StrEnum 持久化。消息编辑与侧会话也经同一端口，避免多套 transcript 读写路径。

## 后果

正面：服务层与图框架解耦，检查点格式变化不外溢；中断/续答的读写收敛到一处，状态一致性更容易保证。负面：端口 API 需要覆盖所有 server 侧用例，否则会出现绕过端口的“临时直连”；被中断回合的修补逻辑复杂，需用测试覆盖消息编辑、取消、超时续答等分支。
