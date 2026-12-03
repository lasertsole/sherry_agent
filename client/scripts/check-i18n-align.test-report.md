# i18n 对齐守卫 — 测试报告

日期：2026-12-03

## 背景与目标

执行 `TODO/计划_前端i18n对齐pre-commit守卫_20261203.md`，并用
`TODO/计划_前端QC检查问题修复_20261203.md` 的 i18n 问题作为测试输入。

## 实现（偏离计划之处及原因）

| 计划要求 | 实际实现 | 原因 |
|---|---|---|
| `client/scripts/check-i18n-align.mjs` | ✅ 实现 | 修正了示例代码的 `Set.addAll`（不存在）bug：改为递归 `out.add()`；正则复用现有 `i18nBlocks.test.ts` 的 lookbehind 版本，避免 `emit('send')` 类误报；`<i18n>` 块额外检查四语键结构一致 |
| `client/package.json` 加 `check:i18n` | ✅ 实现 | `pnpm run check:i18n`，支持 `--strict` 通过脚本透传 |
| `client/.husky/pre-commit` + husky devDep | ❌ 改为 `.pre-commit-config.yaml` + `scripts/hooks/i18n-align.sh` | 项目实际使用根级 pre-commit 框架（ruff/eslint/commitlint 都在其中），无 husky；照搬 husky 不会生效 |
| 检查3默认关闭，`--strict` 开启 | ✅ 实现 | hook 默认只跑检查1+2；`I18N_STRICT=1` 时 hook 加 `--strict` |

## QC 报告的 534 缺失 key：核验结论

QC 报告称组件中 534 个 `t()` key 在四个 locale 中缺失。独立扫描当前代码：

- locale 键数：en/zh/ja/ko 各 **846**，键集完全一致。
- 组件静态 `t()` 引用：**1443 个，0 个缺失**（与现有 `i18nBlocks.test.ts` 的静态键解析测试一致，该测试 4 项全过）。
- QC 点名的 `auth.account.save`、`budget.title`、`lspConfig.save` 确实不在 locale 中，**但当前没有任何组件引用它们**。

结论：QC 的 534 是**过期/误报数据**（疑似扫描了旧版本或把非翻译调用计入）。守卫仍以这些 key 作为 strict 模式的测试输入，确认能被拦截。

## 测试结果

使用隔离 fixture（`/tmp/i18n-guard-fixture`，最小 locale + 含问题和修复的 `.vue`）：

| # | 验收条件 | 输入 | 结果 |
|---|---|---|---|
| 1 | en 加 key、zh 不加 | fixture en 注入 `auth.newKey` | ✅ 报错 `zh.json missing (1): auth.newKey`（ja/ko 同样） |
| 2 | `<i18n>` 块只写 en/zh | fixture 块缺 ja/ko | ✅ 报错 `block #1: ja, ko` |
| 3 | strict 模式用缺失 key | `t('auth.account.save')`、`t('budget.title')`（QC 点名） | ✅ 报错两项 missing translation keys |
| 4 | 全部对齐 | 补齐四语 + 移除缺失引用 | ✅ 默认与 strict 均通过 |

真实仓库验证：

- `uv run --no-sync pre-commit run i18n-align --all-files` → **Passed**。
- 临时在 `en.json` 注入哨兵 key 后再次运行 → **Failed**，输出 `zh/ja/ko.json missing: __i18n_guard_probe__.probe`；恢复后重新 Passed，locale 文件 git diff 为空。

当前真实代码：默认模式 `✓ i18n alignment passed (4 locales, 846 keys, 119 SFCs)`；strict 模式同样通过。
