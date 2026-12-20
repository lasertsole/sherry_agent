# ADR-0006：用 WASM 插件宿主承载进程内沙箱函数

- 日期：2026-12-09
- 状态：已采纳（已实现）
- 决策者：项目维护者
- 依据：实现与测试见 `wiki/wasm-plugins/README.md` 与 `agent/tools/wasm_plugin/`

## 背景

本 ADR 记录 WASM 插件宿主的架构设计。实现已落地于 `agent/tools/wasm_plugin/`（宿主/发现/能力校验/工具包装）、`server/service/wasm_plugin_service.py` + `server/trigger/http/wasm_plugins.py`（管理 API）与前端资产库 WASM 插件 tab。

需要让用户/第三方提供可扩展函数，又不能发展为 fork 主程序或启动外部进程。原生动态库等于把任意代码权限交给插件；子进程沙箱安全但启动与 IPC 开销大，难以细粒度计量。需要一种在进程内运行、但默认无外部权限、可精确计量 CPU/内存的宿主方案。

## 决策

采用 WASM 作为插件二进制格式，在进程内运行，宿主通过显式授权表暴露能力：默认无文件系统、网络、进程访问，只有被授予的 host function 可调用。运行时设置 fuel（指令数）与内存上限，超时或超限即终止，确保插件不能独占线程。插件产出通过线性内存与宿主按约定 ABI 交换，宿主侧做输入/输出校验。插件的调度仍走既有 `MAIN` lane（`runtime/lane.lane_slot`），因此 CPU 密集插件会占用对应 lane 预算，不会绕过并发控制。宿主函数绝不把 Python 异常跨 FFI 边界抛给 wasmtime（会触发 SIGABRT），改为记录错误并在 WASM 运行结束后统一返回。插件清单与版本由配置管理，加载失败 fail-open，不影响主流程。

## 后果

正面：无需子进程即可获得强隔离与确定性资源上限，扩展不需要改主代码；能力默认关闭，权限扩散面小。负面：WASM ABI 与 host function 接口一旦发布就需保持兼容；复杂语言特性（线程、异步）支持有限；fuel 计量对纯计算型负载仍有开销，需要在插件信任度与性能之间权衡。
