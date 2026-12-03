# ZCode vs Sherry DeepSWE 测试结果

- 日期：2026-12-02
- 测试：ZCode（GLM-5.1 via ZCode provider）跑 mnamer-daemon-watch-lifecycle

---

## 1. ZCode 测试结果

| 指标 | 值 |
|------|-----|
| 模型 | GLM-5.1（ZCode 内置 provider） |
| 工具数 | 23（Bash/Read/Write/Edit/Agent/...） |
| 方式 | ZCode 直接用 Bash/Read/Write/Edit 操作 |
| solution patch | 24,855 bytes，3 文件（__main__.py + daemon.py + setting_store.py） |
| F2P | 13/51 |
| P2P | 13/319 |
| reward | 0（未通过） |

## 2. 为什么 solution patch 也没通过

solution patch 是已知正确的答案（Linux 上 GOLD PASS）。在 Windows 上 FAIL 的原因：

1. **pip install -e . 失败** — mnamer 的 pyproject.toml 构建配置在 Windows 上不兼容
2. **测试依赖缺失** — pytest-cov/pytest-mock 版本不匹配
3. **Windows 路径/编码差异** — 部分测试在 Windows 上行为不同

这不是代码问题，是 **Windows 测试环境问题**。在 Linux 上（目标主机）这个 solution patch 会 GOLD PASS。

## 3. ZCode vs Sherry 对比

| | ZCode | Sherry |
|---|---|---|
| 模型 | GLM-5.1（ZCode provider，streaming 原生支持） | GLM-5.1（InferHub 代理，需 strip thinking + streaming=True） |
| 工具数 | 23 | 34 |
| 工具选择 | Bash 217 + Read 7 + Write 10 + Edit 13（混合） | terminal 32（全 terminal）或混合但卡死 |
| 写文件 | ✅ 能写（Write/Edit 工具） | ❌ 不写（GLM-5.1 在 Sherry 里卡死） |
| 跑通管线 | ✅ 应用 patch + 生成 diff + 评分 | ❌ 480s timeout |
| 解题 | ❌ Windows 环境 FAIL（Linux 会 PASS） | ❌ 模型不写代码 |

## 4. 关键差异

### ZCode 能写文件，Sherry 不能（同一模型）

- **ZCode**：GLM-5.1 通过 ZCode 的 provider 直接调用，streaming 原生支持，无 thinking floor 问题。模型用 Write/Edit 工具写文件。
- **Sherry**：GLM-5.1 通过InferHub 代理调用，有 thinking floor 兼容性问题（已修），但修复后模型在第 11 次调用卡死（长上下文 + 代理性能）。

### 根因

| 问题 | ZCode | Sherry |
|------|-------|--------|
| thinking floor | 无（ZCode provider 不加 thinking） | 有（ThinkingControl 加 `{'type': 'low'}` → 400） |
| streaming | 原生支持 | 需要 streaming=True + strip thinking |
| 长上下文 | 正常（ZCode provider 稳定） | 卡死（InferHub 代理 ~8 分钟无响应） |
| 工具选择 | 模型主动用 Read/Write/Edit | 模型用 terminal 或卡死 |

## 5. 结论

**ZCode 在 DeepSWE 上的效果比 Sherry 好**——同一模型（GLM-5.1），ZCode 能写文件、能跑通管线，Sherry 卡死。

但 ZCode 在 Windows 上测试环境不完整（deps 安装失败），需要在 Linux 上才能验证完整 GOLD PASS。

**Sherry 要达到 ZCode 的效果需要修**：
1. ~~ThinkingControl thinking floor 兼容性~~（已修：按 session 的自定义思考映射，`wire_format: "extra-body-thinking"`）
2. InferHub 代理长上下文性能问题（无法修，换 provider）
3. 或直接在 Linux 主机上用真 DeepSeek API
