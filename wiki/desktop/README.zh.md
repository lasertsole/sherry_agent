# 桌面自动化（CUA）

桌面自动化让 Sherry 能感知并操控原生桌面应用：截取屏幕、读取无障碍树、点击、拖拽、输入文字和按键。它与驱动应用内网页的 `browser` 是两套独立能力。

## 开启与工具面

该能力默认关闭。当 `SHERRY_DESKTOP_AGENT_ENABLED=0` 时，不注册工具、不展示技能、也不导入任何桌面库。设置 `SHERRY_DESKTOP_AGENT_ENABLED=1` 后会注册一个合并工具：

```
desktop(action="screenshot"|"get_state"|"click"|"drag"|"type"|"press_key"|"scroll"|"list_apps"|"list_windows"|"focus_app"|"set_value"|"check_state")
```

模型先用 `get_state` 或 `screenshot` 观察，再执行动作，随后验证。技能文件是 `skills/builtin/core/desktop/SKILL.md`；隐藏工具时也会把它从索引中隐藏。

## 分层与后端

| 层 | 能力 | 实现 |
| --- | --- | --- |
| L1 | 截图与坐标输入 | `mss`, `pyautogui`, `pynput` |
| L2 Windows | UIA 无障碍树 | `pywinauto` |
| L2 macOS | AXUI 无障碍树 | `atomacos` |
| L2 Linux | AT-SPI 无障碍树 | `pyatspi` |
| L3 | 进程与窗口列表 | `psutil`, platform window APIs |

`create_backend()` 检测平台，并在首次使用时导入对应的 L2 库。若库缺失且 `SHERRY_DESKTOP_ALLOW_PIXEL_FALLBACK=1`，像素后端仍可用：截图、坐标点击、拖拽和键盘输入照常工作，语义动词返回可读错误。`SHERRY_DESKTOP_BACKEND` 可为专用主机固定 `win32`、`darwin`、`linux` 或 `pixel`。

## 状态与截图

`get_state` 将无障碍节点格式化为 `[e3] tag=button «Save» enabled=true`，名称和值按 `state_max_text_chars` 截断，元素数量受 `state_max_elements` 限制。截图保存在被忽略的 `temp/desktop-captures/` 目录，按 `screenshot_scale` 缩放，并在模型支持视觉时作为原生图片块附加。`SHERRY_DESKTOP_AUTO_SCREENSHOT=1` 会在改变状态的动词之后附上一张新截图。

## 审批与安全

桌面控制作用于用户真实屏幕，因此当 `SHERRY_DESKTOP_REQUIRE_APPROVAL=1` 时，会话中的首次调用会挂起图并弹出 HITL 审批卡；该会话后续调用复用这一决定。拒绝会在任何后端调用之前停止动词。工具带有 `main_only` 元数据，子代理永远不会继承它。macOS 还需要在系统设置中授予辅助功能和屏幕录制权限。

## 配置与验证

边界值集中在 `config/features/infra_side/desktop_agent.py`，开关由 `.network` 注入，测试位于 `tests/agent/tools/desktop/`。验证包括拆分 pytest 门禁、`scripts/verify_feature.sh`、打包版 e2e 套件，以及文档 parity、链接与语言门禁。
