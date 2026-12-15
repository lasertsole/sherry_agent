# 计划：激活 pre-commit 钩子 + ci.yml basedpyright/diff-coverage blocking

- 日期：2026-12-15
- 状态：**待评审**
- 来源：2026-12-15 核实发现 `core.hooksPath` 被设为 `C:\Users\...\rework-tracker`，覆盖 `.git/hooks/`，导致 `.pre-commit-config.yaml` 的三阶段闸门（含 pre-push basedpyright）全部不跑。同时 ci.yml 无 basedpyright step。用户要求：出计划装钩子；advisory 升 blocking。
- 风险等级：**中** —— 改 git hooksPath 配置 + ci.yml 加 blocking step

---

## 0. 现状

**`.pre-commit-config.yaml` 存在且完善**（三阶段）：
- pre-commit（<5s）：ruff check + format + file-size + naming + boundary + frontend-fix + eslint + i18n + no-non-english-comments + vendored-security
- commit-msg（<1s）：commitlint
- pre-push（<60s）：**basedpyright incremental** + import-linter + atomic-write audit (advisory)
- manual：vue-tsc + dpdm + knip

**但全部不跑**——`core.hooksPath = C:\Users\swx1456303\.git-ai-tracker\rework-tracker` 覆盖了 `.git/hooks/`。`pre-commit install` 写入 `.git/hooks/` 的钩子被 hooksPath 绕过。

**ci.yml 无 basedpyright**——Python 类型检查只在 weekly type-debt ratchet（Mondays 03:17）跑，PR 里类型错误能过。

---

## 1. 目标

1. **激活 pre-commit 钩子**——解决 hooksPath 冲突，让 `.pre-commit-config.yaml` 的三阶段闸门实际运行。
2. **ci.yml 加 basedpyright blocking step**——不再 advisory，直接 blocking（用户要求"advisory 升 block"）。
3. **ci.yml 加 diff-coverage blocking step**——同上，直接 blocking。
4. **`setup-dev.sh` 确保钩子安装**——新 clone 后一行命令激活。

---

## 2. 设计

### 2.1 激活 pre-commit 钩子（解决 hooksPath 冲突）

**问题**：`core.hooksPath` 指向 AI tracker，覆盖 `.git/hooks/`。

**方案**：pre-commit 支持 `core.hooksPath` 不兼容——需要让 pre-commit 写入 hooksPath 指向的目录，或取消 hooksPath。

**推荐方案 A（取消 hooksPath，AI tracker 改用 `.git/hooks/` 里的独立钩子）**：
```bash
# setup-dev.sh 增加
git config --unset core.hooksPath  # 恢复 .git/hooks/ 为钩子目录
uv run pre-commit install --install-hooks  # 写 pre-commit/pre-push/commit-msg 到 .git/hooks/
```
AI tracker 的 rework-tracker 如果需要 git 钩子，改为在 `.git/hooks/` 里放一个独立脚本（或 pre-commit 的 `repo: local` hook），不覆盖整个 hooksPath。

**方案 B（pre-commit 写入 hooksPath 目录）**：
```bash
# 让 pre-commit 写到 AI tracker 的目录
PRE_COMMIT_HOOK_PATH=$(git config core.hooksPath)
uv run pre-commit install --hook-path "$PRE_COMMIT_HOOK/pre-commit"
# ... 但 pre-commit 不支持 --hook-path，此方案不可行
```

**方案 C（hooksPath 不动，pre-commit hooks 复制到 hooksPath 目录）**：
```bash
# 手动 symlink pre-commit 生成的钩子到 hooksPath 目录
HOOKS_DIR=$(git config core.hooksPath)
ln -sf "$(pwd)/.git/hooks/pre-commit" "$HOOKS_DIR/pre-commit"
ln -sf "$(pwd)/.git/hooks/pre-push" "$HOOKS_DIR/pre-push"
ln -sf "$(pwd)/.git/hooks/commit-msg" "$HOOKS_DIR/commit-msg"
```
脆弱（symlink 跨路径），不推荐。

**推荐 A**。需要确认 AI tracker 是否可以改为不占用 hooksPath（而是注册为 pre-commit 的 `repo: local` hook）。

### 2.2 ci.yml 加 basedpyright blocking

在 ci.yml ruff job（`:82-92`）后加独立 job：

```yaml
  typecheck:
    name: Basedpyright (blocking)
    runs-on: ubuntu-latest
    timeout-minutes: 20
    steps:
      - uses: actions/checkout@v4
      - name: Install uv + Python 3.13
        uses: astral-sh/setup-uv@v6
        with:
          python-version: "3.13"
          enable-cache: true
          cache-dependency-glob: uv.lock
      - name: Install locked deps (minus heavy)
        run: >
          uv sync --frozen
          --no-install-package llama-cpp-python
          --no-install-package funasr
          --no-install-package torch
      - name: Type check product trees
        run: uv run --no-sync basedpyright agent/ server/ runtime/ config/ pub/
```

**直接 blocking**（无 `continue-on-error`）——`exit 1` → job 红 → PR 阻塞。当前 baseline total=0 → 任何类型错误都会让 basedpyright exit 1 → 拦住。

**与 weekly type-debt ratchet 的关系**：ci.yml typecheck = 每 PR blocking（全树）；weekly = baseline 比对 + 指纹（ratchet 语义）。两层互补。

### 2.3 ci.yml 加 diff-coverage blocking

在 ci.yml pytest job 后加：

```yaml
  diff-coverage:
    name: Diff coverage (blocking, ≥60%)
    runs-on: ubuntu-latest
    timeout-minutes: 20
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0  # 需要对比 base branch
      - name: Install uv + Python 3.13
        uses: astral-sh/setup-uv@v6
        with:
          python-version: "3.13"
          enable-cache: true
          cache-dependency-glob: uv.lock
      - name: Install locked deps (minus heavy)
        run: >
          uv sync --frozen
          --no-install-package llama-cpp-python
          --no-install-package funasr
          --no-install-package torch
      - name: Run tests with coverage
        run: >
          uv run --no-sync pytest tests/ -m "not llm_e2e"
          --cov=agent --cov=server --cov=context_engine
          --cov=pub --cov=runtime --cov=workspace
          --cov-report=json:coverage.json
      - name: Check diff coverage
        run: |
          uv pip install diff-cover
          diff-cover coverage.json
          --compare-branch=origin/${{ github.base_ref }}
          --fail-under=60
```

**直接 blocking**（`--fail-under=60`，无 `continue-on-error`）——新增/变更行覆盖率 <60% → exit 1 → PR 阻塞。初始阈值 60% 可后续上调。

### 2.4 setup-dev.sh 确保钩子安装

```bash
# 3. Git hooks (pre-commit, commit-msg, pre-push via .pre-commit-config.yaml)
git config --unset core.hooksPath 2>/dev/null || true  # 清除 hooksPath 覆盖
uv run pre-commit install --install-hooks
echo "Pre-commit hooks installed (pre-commit + commit-msg + pre-push)"
```

---

## 3. 实施顺序

1. **2.1 激活钩子**——确认 AI tracker 是否可释放 hooksPath；`setup-dev.sh` 加 unset + install；验证 `git push` 时 basedpyright/import-linter 实际跑。
2. **2.2 ci.yml basedpyright blocking**——加 typecheck job；验证当前零债务状态下 pass。
3. **2.3 ci.yml diff-coverage blocking**——加 diff-coverage job；初始阈值 60%，跑一次看实际 diff-coverage 水平再调。
4. **2.4 setup-dev.sh**——一行 `git config --unset core.hooksPath` + `pre-commit install`。

---

## 4. 验收

### 4.1 测试命令

```bash
# 钩子激活
git config core.hooksPath  # → 空（unset）
ls .git/hooks/pre-commit .git/hooks/pre-push .git/hooks/commit-msg  # → 存在
echo "x: int = 'oops'" >> agent/core.py && git add agent/core.py
git commit -m "test: type error"  # → pre-commit 可能过（ruff 不管类型），但 pre-push basedpyright 拦
git push  # → basedpyright incremental 报类型错误 → 拦
git checkout agent/core.py

# ci.yml basedpyright
uv run --no-sync basedpyright agent/ server/ runtime/ config/ pub/  # → exit 0（当前零债务）

# diff-coverage
uv run --no-sync pytest tests/ -m "not llm_e2e" --cov=agent --cov=server --cov=context_engine --cov=pub --cov=runtime --cov=workspace --cov-report=json:coverage.json
diff-cover coverage.json --compare-branch=origin/main --fail-under=60
```

### 4.2 完成定义（DoD）

- [ ] `core.hooksPath` unset（或 AI tracker 改为 pre-commit local hook）。
- [ ] `pre-commit install` 写入 `.git/hooks/`；`git push` 时 basedpyright/import-linter 实际跑。
- [ ] ci.yml 有 `typecheck` job（basedpyright，**blocking**，无 `continue-on-error`）。
- [ ] ci.yml 有 `diff-coverage` job（**blocking**，`--fail-under=60`）。
- [ ] `setup-dev.sh` 有 `git config --unset core.hooksPath` + `pre-commit install`。
- [ ] 当前代码库：basedpyright pass（零债务）、diff-coverage ≥60%（或调阈值）。

---

## 5. 与其它计划的关系

- **`计划_type_debt棘轮加固`**：本计划取代其 P0-1（ci.yml basedpyright）和 P1-5（diff-coverage）——从 advisory 改为 **blocking**（用户要求）；P0-2（钩子安装）合并到本计划 2.1/2.4；P0-3（指纹化）保留但低优先（baseline=0 无 mask 风险）。
- **`计划_死代码与死配置ratchet`**：死配置键 ratchet 仍 blocking（ci.yml hygiene job）；vulture advisory **砍**（用户砍了 advisory，vulture 因动态调用误报不做 blocking）。
- **`计划_测试目录镜像advisory`**：**砍**（advisory 没意义，diff-coverage 管实质）。
- **`计划_棘轮基线完整性`**：**搁置**（单人项目不需要 CODEOWNERS/auto-commit）。
