# ADR-0016：Fleet 多租户入口配合单元监督进程

- 日期：2026-12-09
- 状态：已采纳
- 决策者：项目维护者

## 背景

需要在一台机器上为多个用户/租户运行隔离的 agent 实例（cell），同时对外提供统一入口、登录与 SPA。直接让每个实例监听不同端口并暴露给前端，会带来端口管理、认证重复、进程崩溃无人拉起、日志与资源限制缺失等问题。

## 决策

`fleet/` 实现多租户入口：`fleet/ingress.py` 负责集中用户/JWT cookie、cell 注册表、loopback HTTP/WS 代理与 SPA fallback；`fleet/manager.py` 与 `fleet/container_manager.py` 提供裸机进程与 Docker/Podman 容器两种后端。每个 cell 由独立 supervisor 管理，负责重启、端口锁、日志轮转、ulimit/cgroup 限额；提供备份/恢复，并共享一个守护进程所有者（`python -m fleet`）。前端只与入口通信，由入口按会话路由到对应 cell。

## 后果

正面：租户隔离、认证统一、崩溃自愈、资源上限可控；进程与容器后端可切换，便于不同部署环境。负面：入口成为单点，需要自身高可用与端口锁防冲突；容器后端依赖宿主 Docker/Podman 权限；supervisor 的重启策略若配置不当会掩盖真实故障，需配合日志与告警。
