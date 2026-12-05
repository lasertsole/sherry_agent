# i18n 对齐统一检查 — 测试报告

日期：2026-12-03

## 目标与结果

把原来分散在 `locales.test.ts`、`i18nBlocks.test.ts` 和 pre-commit 脚本中的规则**取并集**，合并为一个实现：`client/scripts/i18n-align-core.mjs`。vitest 与 pre-commit CLI 都调用它，删除了旧的两份测试和 `locale-language.ts`，不再有 `--strict` / `I18N_STRICT` 双模式。

## 统一后的规则（并集）

1. 四个中央 locale 的扁平 key 集合、插值占位符、根命名空间与 zh 基准一致。
2. 中央值语言正确：`en` 不含 CJK，`ja`/`ko` 不含简体专用字。
3. 每个 SFC `<i18n lang="json">` 块声明四语、块内 key 结构一致、值语言正确。
4. SFC 内静态 `t()` / `tm()` / `safeT()` / `$t()` key 必须能在中央 locale 或本文件内联块中解析。静态引用正则保留原 lookbehind（不误报 `emit('send')` 之类方法调用），动态 key 不在范围内。

## 隔离 fixture 验证

在临时目录中构造最小 `client/` + 共享 `scripts/data/simplified_chinese_only.txt`，逐项注入违规并确认被拦截：

| # | 注入违规 | 拦截结果 |
|---|---|---|
| 1 | `en.json` 多出 key | `extra keys` ✅ |
| 2 | `ja.json` 值缺少 `{name}` 占位符 | `placeholder mismatch at greeting.hello` ✅ |
| 3 | `ko.json` 根命名空间改写 | `root namespaces differ` ✅ |
| 4 | `en.json` 值含中文 | `CJK in English value` ✅ |
| 5 | `ja.json` 值含简体专用字 | `Simplified-only characters` ✅ |
| 6 | SFC `<i18n>` 块只写 en/zh | `missing locales ja, ko` ✅ |
| 7 | SFC 块 ja 少一个 key | `key parity mismatch` ✅ |
| 8 | SFC 块 en 值含中文 | `CJK in English value` ✅ |
| 9 | `t('missing.key')` | `unresolved static key missing.key` ✅ |
| 10 | `safeT('missing.safe')` + `$t('missing.dollar')` | 两个 key 均被拦截 ✅ |

基线 fixture 无违规时 `issues` 为空。

## 真实仓库验证

- `node client/scripts/check-i18n-align.mjs` → `✓ i18n alignment passed (4 locales, 846 keys, 119 SFCs, 1443 static refs)`
- `vitest run app/composables/__tests__/i18n-align.test.ts` → 1 file / 1 test passed
- `pre-commit run i18n-align --all-files` → Passed
- ESLint on `i18n-align-core.mjs` / `check-i18n-align.mjs` / `i18n-align.test.ts` → clean

## QC 报告的 534 缺失 key

前端 QC 报告中的 `auth.account.save` / `budget.title` 等 534 个 key 属于过期或误报数据：当前代码四语各 846 个 key、1443 个静态引用、0 个缺失；这些 key 当前没有任何组件引用。统一检查以这些 key 作为 fixture 输入时可稳定拦截。
