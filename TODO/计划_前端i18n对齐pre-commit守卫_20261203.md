# 计划：前端 i18n 四国语对齐 pre-commit 守卫

- 日期：2026-12-03
- 状态：**待评审**
- 来源：前端 QC 扫描发现 534 个 `t('...')` 引用的翻译 key 在所有 4 个 locale 文件中缺失。当前 locale 文件之间是对齐的（en/zh/ja/ko 键集相同），<i18n> 块也都有 4 国语。但缺少 pre-commit 机制防止未来失配。

---

## 1. 现状

### 数据源

| 来源 | 格式 | 数量 |
|---|---|---|
| `app/i18n/locales/{en,zh,ja,ko}.json` | JSON 文件 | 4 个，各 846 个叶子 key |
| `.vue` 文件内 `<i18n lang="json">` 块 | 内联 JSON，含 `en`/`zh`/`ja`/`ko` 顶层 | 47 个组件 |

### 当前对齐状态（已验证）

| 检查 | 结果 |
|---|---|
| 4 个 locale 文件键集一致 | ✅ zh/ja/ko 各自与 en 完全一致 |
| 47 个 `<i18n>` 块都有 4 国语 | ✅ 无缺失语言 |
| 组件中 `t('...')` 引用的 key 在 locale 或 `<i18n>` 中存在 | ❌ 534 个 key 缺失（所有 locale 都缺，不是失配） |

### 问题

虽然当前 locale 文件之间对齐，但没有机制防止：
- 编辑 en.json 加了一个 key，忘了在 zh.json 里加
- 编辑 `<i18n>` 块加了 en/zh，忘了 ja/ko
- 在组件里用 `t('new.key')`，忘了在 locale 文件里加翻译

---

## 2. 方案：i18n 对齐检查脚本 + husky pre-commit

### 2.1 检查脚本

**文件**：`client/scripts/check-i18n-align.mjs`

三个检查：

**检查 1：locale 文件键集对齐**

```javascript
// 读取 4 个 locale JSON，flatten 成 key set，diff
// 如果 en 有 `auth.account.save` 但 zh 没有 → 报错
// 输出示例：
// ✗ locale alignment failed:
//   zh.json missing: auth.account.save, budget.title
//   ja.json missing: auth.account.save
//   ko.json extra: deprecated.key
```

**检查 2：`<i18n>` 块语言完整性**

```javascript
// 遍历所有 .vue 文件，提取 <i18n> 块 JSON
// 检查每个块是否有 en/zh/ja/ko 四个顶层 key
// 输出示例：
// ✗ <i18n> block in BrowserPanel.vue missing languages: ja, ko
```

**检查 3：`t('...')` 引用覆盖**

```javascript
// 遍历所有 .vue 文件的 template 和 script，提取 t('...') / safeT('...') 引用
// 检查每个 key 是否存在于 locale 文件或该组件的 <i18n> 块中
// 输出示例：
// ✗ missing translation keys:
//   AccountSettingsPanel.vue: auth.account.save (not in locales, not in <i18n>)
//   TokenBudgetPanel.vue: budget.hint (not in locales, not in <i18n>)
```

### 2.2 脚本实现

```javascript
// client/scripts/check-i18n-align.mjs
import { readFileSync, readdirSync, statSync } from 'fs';
import { join, extname, relative } from 'path';

const LOCALES = ['en', 'zh', 'ja', 'ko'];
const LOCALE_DIR = 'app/i18n/locales';
const APP_DIR = 'app';
const ROOT = process.cwd();

// --- 工具函数 ---
function flattenKeys(obj, prefix = '') {
  const keys = new Set();
  for (const [k, v] of Object.entries(obj)) {
    const key = prefix ? `${prefix}.${k}` : k;
    if (v && typeof v === 'object' && !Array.isArray(v)) {
      keys.addAll(flattenKeys(v, key));  // 递归
    } else {
      keys.add(key);
    }
  }
  return keys;
}

function loadLocale(lang) {
  const raw = readFileSync(join(ROOT, LOCALE_DIR, `${lang}.json`), 'utf-8');
  return flattenKeys(JSON.parse(raw));
}

function extractI18nBlocks(vueContent) {
  // 提取 <i18n lang="json">...</i18n> 块
  const matches = [...vueContent.matchAll(/<i18n[^>]*>([\s\S]*?)<\/i18n>/g)];
  return matches.map(m => {
    try { return JSON.parse(m[1].trim()); }
    catch { return null; }
  }).filter(Boolean);
}

function extractTKeys(vueContent) {
  // 提取 t('...') / safeT('...') / $t('...') 引用
  const keys = new Set();
  const patterns = [
    /\bt\(['"]([^'"]+)['"]/g,
    /\bsafeT\(['"]([^'"]+)['"]/g,
    /\$t\(['"]([^'"]+)['"]/g,
  ];
  for (const re of patterns) {
    for (const m of vueContent.matchAll(re)) {
      keys.add(m[1]);
    }
  }
  return keys;
}

function walkVueFiles(dir, files = []) {
  for (const name of readdirSync(dir)) {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) {
      walkVueFiles(path, files);
    } else if (extname(path) === '.vue') {
      files.push(path);
    }
  }
  return files;
}

// --- 检查 1：locale 对齐 ---
function checkLocaleAlignment() {
  const errors = [];
  const localeKeys = {};
  for (const lang of LOCALES) {
    localeKeys[lang] = loadLocale(lang);
  }
  const enKeys = localeKeys.en;
  for (const lang of ['zh', 'ja', 'ko']) {
    const missing = [...enKeys].filter(k => !localeKeys[lang].has(k));
    const extra = [...localeKeys[lang]].filter(k => !enKeys.has(k));
    if (missing.length || extra.length) {
      errors.push({ lang, missing, extra });
    }
  }
  return errors;
}

// --- 检查 2：<i18n> 块语言完整性 ---
function checkI18nBlocks() {
  const errors = [];
  const vueFiles = walkVueFiles(join(ROOT, APP_DIR));
  for (const file of vueFiles) {
    const content = readFileSync(file, 'utf-8');
    const blocks = extractI18nBlocks(content);
    for (const block of blocks) {
      const langs = Object.keys(block);
      const missing = LOCALES.filter(l => !langs.includes(l));
      if (missing.length) {
        errors.push({ file: relative(ROOT, file), missing });
      }
    }
  }
  return errors;
}

// --- 检查 3：t() 引用覆盖 ---
function checkTKeyCoverage() {
  const errors = [];
  // 合并所有 locale key + 组件 <i18n> 块 key
  const allLocaleKeys = new Set();
  for (const lang of LOCALES) {
    for (const k of loadLocale(lang)) allLocaleKeys.add(k);
  }
  const vueFiles = walkVueFiles(join(ROOT, APP_DIR));
  for (const file of vueFiles) {
    const content = readFileSync(file, 'utf-8');
    const tKeys = extractTKeys(content);
    // 该组件的 <i18n> 块 key
    const blockKeys = new Set();
    for (const block of extractI18nBlocks(content)) {
      for (const lang of LOCALES) {
        if (block[lang]) {
          for (const k of flattenKeys(block[lang])) blockKeys.add(k);
        }
      }
    }
    // 检查每个 t() 引用
    for (const key of tKeys) {
      if (!allLocaleKeys.has(key) && !blockKeys.has(key)) {
        errors.push({ file: relative(ROOT, file), key });
      }
    }
  }
  return errors;
}

// --- 主入口 ---
let failed = false;

const localeErrors = checkLocaleAlignment();
if (localeErrors.length) {
  failed = true;
  console.error('✗ locale alignment failed:');
  for (const { lang, missing, extra } of localeErrors) {
    if (missing.length) console.error(`  ${lang}.json missing: ${missing.slice(0, 20).join(', ')}${missing.length > 20 ? ` (+${missing.length - 20} more)` : ''}`);
    if (extra.length) console.error(`  ${lang}.json extra: ${extra.slice(0, 20).join(', ')}`);
  }
}

const blockErrors = checkI18nBlocks();
if (blockErrors.length) {
  failed = true;
  console.error('✗ <i18n> block language coverage failed:');
  for (const { file, missing } of blockErrors) {
    console.error(`  ${file}: missing ${missing.join(', ')}`);
  }
}

const coverageErrors = checkTKeyCoverage();
if (coverageErrors.length) {
  failed = true;
  console.error('✗ missing translation keys (t() references not in locales or <i18n>):');
  for (const { file, key } of coverageErrors.slice(0, 50)) {
    console.error(`  ${file}: ${key}`);
  }
  if (coverageErrors.length > 50) {
    console.error(`  ... and ${coverageErrors.length - 50} more`);
  }
}

if (failed) {
  console.error('\ni18n alignment check FAILED. Fix the above before committing.');
  process.exit(1);
} else {
  console.log('✓ i18n alignment check passed');
  process.exit(0);
}
```

### 2.3 husky pre-commit 安装

**文件**：`client/package.json`

```json
{
  "scripts": {
    "check:i18n": "node scripts/check-i18n-align.mjs"
  },
  "devDependencies": {
    "husky": "^9"
  }
}
```

**文件**：`client/.husky/pre-commit`

```sh
#!/bin/sh
pnpm run check:i18n
```

### 2.4 渐进式启用

当前有 534 个缺失 key，直接启用会阻止所有提交。分两步：

**第一步**：先只启用检查 1（locale 对齐）和检查 2（`<i18n>` 块语言完整性），不启用检查 3（`t()` 覆盖）：

```javascript
// 只跑检查 1 + 检查 2，检查 3 加 --strict 标志才跑
const strict = process.argv.includes('--strict');
if (strict) {
  const coverageErrors = checkTKeyCoverage();
  // ...
}
```

**第二步**：补齐 534 个缺失 key 后，启用检查 3。

---

## 3. 改动清单

| 文件 | 改动 |
|---|---|
| `client/scripts/check-i18n-align.mjs` | 新建检查脚本 |
| `client/package.json` | 加 `check:i18n` script + husky devDep |
| `client/.husky/pre-commit` | 新建 pre-commit hook |

---

## 4. 验收

| 条件 | 结果 |
|---|---|
| 编辑 en.json 加 key，不编辑 zh.json | pre-commit 报错：`zh.json missing: new.key` |
| 编辑 `<i18n>` 块只加 en/zh | pre-commit 报错：`Component.vue: missing ja, ko` |
| `--strict` 模式下用 `t('missing.key')` | pre-commit 报错：`Component.vue: missing.key` |
| 所有 locale 对齐 + `<i18n>` 块完整 | pre-commit 通过 |
