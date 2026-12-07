# 计划：pre-commit 文件行数约束

- 建档日期：2026-12-07
- 状态：**待执行**
- 目标：在 pre-commit 阶段拦截新文件超过行数阈值，防止大文件无预警积累
- 非目标：不阻塞已有大文件的修改（grandfather 原则）；不强制拆分已有文件

---

## 0. 背景

### 后端现状

| 文件 | 行数 | 状态 |
|---|---|---|
| `browser_manager.py` | 2,236 | 已有拆包计划 |
| `terminal/core.py` | 1,381 | 已有拆包计划 |
| `code_intel/query.py` | 1,237 | 已有拆包计划 |
| `memory.py` | 1,198 | 接近阈值 |
| `shadow_git.py` | 1,194 | 接近阈值 |

这三个文件的存在说明：没有门控时，文件会在不知不觉中增长到难以维护的规模。

### 前端现状——比后端更严重

| 文件 | 行数 |
|---|---|
| `ConfigPanel.vue` | **2,517** |
| `PersonaPanel.vue` | **2,218** |
| `CronPanel.vue` | **1,460** |
| `HeartbeatPanel.vue` | **1,353** |
| `index.vue` | **1,300** |
| `LlmModelManager.vue` | **1,171** |
| `BrowserPanel.vue` | **1,090** |
| `use-chat-stream.ts` | **1,077** |
| `bridge/session.ts` | **1,070** |
| `db.ts` | **1,016** |

前端有 **37 个文件超过 500 行**，**95 个文件超过 300 行**。最大的 Vue 文件 2,517 行是后端最大文件（browser_manager 2,236 行）的 1.1 倍。

### 结论：前端需要约束

前端文件大不是因为"Vue SFC 天然大"——2,517 行的 ConfigPanel 是把 10+ 个配置子面板塞在一个组件里。和后端一样，缺乏门控导致积累。前端约束的阈值应比后端宽松（Vue SFC 有 template + script + style 三段），但不能没有。

---

## 1. 阈值设计

| 文件类型 | 阈值 | 理由 |
|---|---|---|
| `.py` | **1,000 行** | 与三大文件拆包计划的目标一致；Python 单文件 1,000 行是社区共识 |
| `.vue` | **500 行** | Vue SFC 含 template + script + style，适当放宽；当前 37 个文件超标但大部分可拆 |
| `.ts` | **500 行** | TS composable/store 与 Python 模块类似，500 行是合理上限 |

### 排除范围

| 路径模式 | 排除理由 |
|---|---|
| `skills/builtin/**` | 第三方脚本（LightRAG 等），不可控 |
| `vendor/**` | vendored LDW 核心，不可控 |
| `evals/**` | benchmark suite，结构性强 |
| `**/__tests__/**` | 测试文件，场景驱动天然偏长 |
| `**/*.test.ts` | 同上 |
| `**/*.integration.test.ts` | 同上 |
| `client/app/i18n/locales/**` | i18n JSON 翻译文件，按语言聚合 |
| `tests/**` | 后端测试同上 |

---

## 2. 钩子设计

### 2.1 策略：新文件阻断 + 已有文件增长告警

- **新文件**（`git diff --cached --diff-filter=A`）超过阈值 → **阻断提交**
- **已有文件**被修改后超过阈值 → **告警但不阻断**（避免阻塞已有大文件的重构工作）
- 已有大文件的拆分由拆包计划驱动，不靠这个钩子强制

### 2.2 钩子脚本

文件：`scripts/hooks/check-file-size.sh`

```bash
#!/usr/bin/env bash
set -euo pipefail

# ── 阈值 ──────────────────────────────────────────────────
PY_MAX=1000
VUE_MAX=500
TS_MAX=500

# ── 排除模式（任一匹配则跳过）──────────────────────────────
exclude_patterns=(
  'skills/builtin/'
  'vendor/'
  'evals/'
  '__tests__/'
  '.test.'
  '.integration.test.'
  'tests/'
  'client/app/i18n/locales/'
)

# ── 获取暂存文件（新增 + 修改，不含删除）────────────────────
staged=$(git diff --cached --name-only --diff-filter=ACM | grep -E '\.(py|vue|ts)$' || true)
[ -z "$staged" ] && exit 0

errors=0
warnings=0

for file in $staged; do
  # 检查排除
  skip=false
  for pat in "${exclude_patterns[@]}"; do
    [[ "$file" == *"$pat"* ]] && skip=true && break
  done
  [ "$skip" = true ] && continue

  # 确定阈值
  case "$file" in
    *.py)  max=$PY_MAX  ;;
    *.vue) max=$VUE_MAX ;;
    *.ts)  max=$TS_MAX  ;;
    *)     continue     ;;
  esac

  # 文件可能已被删除（diff-filter=ACM 不含 D，但安全检查）
  [ ! -f "$file" ] && continue

  lines=$(wc -l < "$file")

  # 判断是否为新增文件
  is_new=$(git diff --cached --diff-filter=A --name-only -- "$file" 2>/dev/null | head -1)

  if [ -n "$is_new" ]; then
    # 新文件：超阈值 → 阻断
    if [ "$lines" -gt "$max" ]; then
      echo "ERROR: new file $file has $lines lines (max $max)" >&2
      errors=$((errors + 1))
    fi
  else
    # 已有文件：超阈值 → 告警（不阻断）
    if [ "$lines" -gt "$max" ]; then
      echo "WARN: $file has $lines lines (max $max) — consider splitting" >&2
      warnings=$((warnings + 1))
    fi
  fi
done

[ "$warnings" -gt 0 ] && echo "($warnings warnings — existing files over threshold, not blocking)" >&2
[ "$errors" -gt 0 ] && echo "ERROR: $errors new file(s) exceed line limit. Split them before committing." >&2 && exit 1

exit 0
```

### 2.3 注册到 .pre-commit-config.yaml

在 `pre-commit` 阶段（fast, <5s）追加：

```yaml
  # ---- file size guard: new files must not exceed line threshold ---------
  - repo: local
    hooks:
      - id: check-file-size
        name: file size limit (py 1000 / vue 500 / ts 500)
        entry: bash scripts/hooks/check-file-size.sh
        language: system
        pass_filenames: false
        stages: [pre-commit]
```

注意：`pass_filenames: false`——脚本自己从 `git diff --cached` 获取文件列表，不依赖 pre-commit 传参。

---

## 3. 前端约束建议

### 3.1 为什么前端也需要

数据说话：前端最大文件 2,517 行（ConfigPanel.vue），比后端最大文件还大。37 个文件超 500 行。这不是"Vue SFC 天然大"能解释的——ConfigPanel 是把系统配置、模型配置、记忆配置、快捷键等 10+ 个面板塞在一个组件里。

### 3.2 前端阈值为什么是 500 而不是 1000

Vue SFC 包含 `<template>` + `<script setup>` + `<style>` 三段。一个合理的单组件：
- template: ~100-200 行
- script: ~100-200 行
- style: ~50-100 行
- 合计：~250-500 行

500 行允许一个功能完整的 SFC，但阻止把多个面板/功能塞进一个文件。当前 37 个超 500 行的 Vue 文件中，大部分是 `pages/home/components/` 下的面板组件——它们应该拆成子组件。

### 3.3 前端已有的拆分模式

项目已有前端组件拆分的先例：
- `pages/home/components/ExtractionSettingsPanel.vue` 是 `PersonaPanel.vue` 和 `SessionPresetPanel.vue` 的子组件
- `ConversationFindBar.vue` 是独立的查找栏，从 `ChatBox.vue` 分离

这些模式可以推广到 ConfigPanel（2517 行）→ 拆成 `ConfigPanel/` 目录 + 子面板组件。

---

## 4. 验证

### 4.1 钩子安装后验证

```bash
# 1. 安装钩子
uv run pre-commit install

# 2. 测试新文件阻断：创建一个 1001 行的 .py 文件并暂存
python -c "print('\n'.join(['x = 1'] * 1001))" > /tmp/test_big.py
cp /tmp/test_big.py agent/tools/test_big.py
git add agent/tools/test_big.py
bash scripts/hooks/check-file-size.sh
# 预期：ERROR: new file agent/tools/test_big.py has 1001 lines (max 1000)

# 3. 测试已有文件告警：修改一个已有大文件
# 预期：WARN: ... has XXX lines (max 1000) — consider splitting

# 4. 测试排除：在 skills/builtin/ 下创建大文件
# 预期：跳过，不报错

# 5. 清理
rm agent/tools/test_big.py
```

### 4.2 现有大文件的影响

| 文件 | 行数 | 钩子行为 |
|---|---|---|
| `browser_manager.py` 2,236 | 修改时告警 | 不阻断——拆包计划驱动 |
| `ConfigPanel.vue` 2,517 | 修改时告警 | 不阻断——鼓励拆分 |
| `terminal/core.py` 1,381 | 修改时告警 | 不阻断——拆包计划驱动 |

已有大文件的拆分由 `计划_三大文件拆包_20261207.md` 驱动。本钩子防止**新的**大文件产生。

---

## 5. 涉及文件

### 新增

- `scripts/hooks/check-file-size.sh`——行数约束钩子脚本

### 修改

- `.pre-commit-config.yaml`——在 pre-commit 阶段追加 `check-file-size` 钩子

### 不修改

- 现有大文件不强制拆分（grandfather 原则）
- 测试文件排除在外
