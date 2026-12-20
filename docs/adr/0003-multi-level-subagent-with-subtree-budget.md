# ADR-0003：多层子 Agent 配合子树预算

- 日期：2026-12-09
- 状态：已采纳
- 决策者：项目维护者

## 背景

复杂任务需要委派给子 agent，但朴素递归会失控：孙 agent 可以比父 agent 活得更久，写权限沿层级扩散，失败的子树占着并发 lane 不放，父 agent 已超时却还在收集子结果。需要一个既能扩展深度、又能在时间/权限/资源上严格收敛的模型。

## 决策

`spawn_subagent_direct()` 接收冻结的 `SpawnRequest`（兼容旧关键词调用）。每次 spawn 带一个 wall-clock 超时，按深度阶梯取值：叶节点用配置值，每上一层乘以 3；该值是**子树预算**——冻结在 `run_timeout_seconds` 上，后代 spawn 的上限是父节点剩余时间（带 1 秒 fail-fast 下限），孙节点永不超过根节点。父节点非 OK 结束时级联 kill 所有后代。角色受 allow-list 约束，写角色只能派生写角色或只读的 researcher/librarian。结果文本上限按服务模型的输出预算缩放并冻结在运行记录上。父节点 lane 满时子任务先进入 PENDING，获得 slot 后才置 RUNNING。

## 后果

正面：递归深度有硬上界，权限只能向只读方向扩散，失败不会遗留“僵尸”占 lane。负面：复杂度高——`monotonic()` 是进程相关的，重启必须 rebase 所有持久化时间戳；PENDING/RUNNING 状态、sweeper 兜底、cascade-kill 都需测试覆盖，否则会出现“明明超时却判定存活”的静默错误。
