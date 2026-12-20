# ADR-0014：按回合记录的轨迹账本

- 日期：2026-12-09
- 状态：已采纳
- 决策者：项目维护者

## 背景

调试与审计需要回答“这一回合究竟发生了什么”：调用了哪些工具、耗时多少、什么时候压缩上下文、哪里报错。日志是易失且 unstructured 的，前端进度面板与 CompletionJudge 又都需要结构化事件。需要一个跨 agent/server 的统一事件账本。

## 决策

`agent/trajectory_events.py` 作为 agent 侧事件生产者，经 `runtime.hooks` 落到 server 侧 `server/service/stream/trajectory.py` 的轨迹账本：每回合一个 ledger，每次工具调用一行（start/end 合并），另有 turn/compact/error 事件。账本复用 SQLite 底座（WAL、按需保留、会话/启动清理）。CompletionJudge 的首轮判定可读取子会话账本来跳过冗余 judge 调用；前端通过推送而非轮询消费事件，断线重连走 `runtime/session/ws_push.py` 的补发机制。

## 后果

正面：一次调用即可还原回合全貌， judge 与 UI 共享同一事实源，避免重复模型调用。负面：事件生产必须覆盖所有工具/错误路径，漏报会让账本不可信；账本写入不能影响主流程延迟，因此采用异步/批量策略；保存的数据可能含敏感参数，需按会话清理策略及时删除。
