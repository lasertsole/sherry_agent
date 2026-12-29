/**
 * Single source of truth for client i18n alignment.
 *
 * Both the vitest gate and the pre-commit hook call this module, so the rules
 * cannot drift between "tests pass" and "commit allowed". The gate is the union
 * of the checks that used to live in locales.test.ts, i18nBlocks.test.ts and
 * check-i18n-align.mjs:
 *
 *   1. four central locale files share the exact flattened key set,
 *      interpolation placeholders and root namespaces;
 *   2. central values are in the right language (en: no CJK; ja/ko: no
 *      Simplified-only characters);
 *   3. every SFC `<i18n lang="json">` block — and every component message
 *      module under app/i18n/locales/components/ imported by an SFC — declares
 *      all four languages with identical key structure and right-language values;
 *   4. every static t()/tm()/safeT()/$t() key in an SFC resolves against the
 *      central locales, that file's inline blocks, or its imported component
 *      message module.
 */
import { existsSync, readFileSync, readdirSync, statSync } from 'node:fs';
import path from 'node:path';

export const LOCALES = ['en', 'zh', 'ja', 'ko'];
const REFERENCE_LOCALE = 'zh';

const I18N_BLOCK_RE = /<i18n[^>]*lang="json"[^>]*>\s*([\s\S]*?)\s*<\/i18n>/g;
const COMPONENT_MESSAGE_RE = /import\s+\w+\s+from\s+['"](?:@|~)\/i18n\/locales\/components\/([^'"]+\.json)['"]/g;
// Keep in sync with the old i18nBlocks.test.ts: the lookbehind rejects
// method-name false positives (emit('send'), split('-'), ...), and only quoted
// literal keys are checked (dynamic keys stay out of scope).
const STATIC_KEY_RES = [
  /(?<![A-Za-z0-9_])t\(\s*['"]([A-Za-z0-9_.-]+)['"]/g,
  /(?<![A-Za-z0-9_])(?:tm|safeT|\$t)\(\s*['"]([A-Za-z0-9_.-]+)['"]/g
];

const CJK_RUN = /[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+/g;
const ALLOWED_TOKENS = ['简体中文', '中文', '日本語', '한국어', '橘雪莉'];
const PLACEHOLDER_RE = /\{(\w+)\}/g;

const simplifiedOnlyCache = new Map();

/** Simplified-only character list shared with the docs language gate. */
function simplifiedOnlySet(root) {
  const file = path.resolve(root, '..', 'scripts', 'data', 'simplified_chinese_only.txt');
  if (!simplifiedOnlyCache.has(file)) {
    const raw = readFileSync(file, 'utf8');
    const chars = raw
      .split('\n')
      .filter(line => !line.trim().startsWith('#'))
      .join('');
    const set = new Set(chars.split('').filter(char => /\S/.test(char)));
    if (set.size === 0) throw new Error(`no Simplified-only characters found in ${file}`);
    simplifiedOnlyCache.set(file, set);
  }
  return simplifiedOnlyCache.get(file);
}

/** Strip allow-listed native language names (the switcher) from a value. */
function scrubbed(value) {
  let text = value;
  for (const token of ALLOWED_TOKENS) text = text.split(token).join(' ');
  return text;
}

/** CJK runs that must not appear in an English value. */
function cjkRunsIn(value) {
  return scrubbed(value).match(CJK_RUN) ?? [];
}

/** Simplified-only characters that must not appear in a ja/ko value. */
function simplifiedOnlyIn(value, root) {
  const set = simplifiedOnlySet(root);
  return [...new Set([...scrubbed(value)].filter(char => set.has(char)))].sort();
}

/** Flatten a nested dict into dot-path leaf keys. */
function flattenKeys(obj, prefix = '', out = new Set()) {
  for (const [key, value] of Object.entries(obj ?? {})) {
    const keyPath = prefix ? `${prefix}.${key}` : key;
    if (value !== null && typeof value === 'object') flattenKeys(value, keyPath, out);
    else out.add(keyPath);
  }
  return out;
}

/** String leaves with their dot paths, for value-language checks. */
function flattenLeaves(node, prefix = '', out = []) {
  if (typeof node === 'string') {
    out.push({ path: prefix, value: node });
    return out;
  }
  if (node === null || typeof node !== 'object') return out;
  for (const [key, child] of Object.entries(node)) {
    flattenLeaves(child, prefix ? `${prefix}.${key}` : key, out);
  }
  return out;
}

/** Placeholder set ({name}) per leaf key. */
function placeholdersOf(dict, prefix = '', out = new Map()) {
  for (const [key, value] of Object.entries(dict ?? {})) {
    const keyPath = prefix ? `${prefix}.${key}` : key;
    if (value !== null && typeof value === 'object') placeholdersOf(value, keyPath, out);
    else {
      const placeholders = new Set();
      for (const match of String(value).matchAll(PLACEHOLDER_RE)) placeholders.add(match[1]);
      out.set(keyPath, placeholders);
    }
  }
  return out;
}

function readJson(file) {
  return JSON.parse(readFileSync(file, 'utf8'));
}

function walkVueFiles(dir, files = []) {
  for (const name of readdirSync(dir)) {
    const full = path.join(dir, name);
    if (statSync(full).isDirectory()) walkVueFiles(full, files);
    else if (full.endsWith('.vue')) files.push(full);
  }
  return files;
}

function parseInlineBlocks(source) {
  return [...source.matchAll(I18N_BLOCK_RE)].map(block => JSON.parse(block[1]));
}

function staticKeysOf(source) {
  return STATIC_KEY_RES.flatMap(re => [...source.matchAll(re)].map(match => match[1]));
}

function sameSet(a, b) {
  if (a.size !== b.size) return false;
  for (const value of a) if (!b.has(value)) return false;
  return true;
}

function list(values, limit = 20) {
  return `${values.slice(0, limit).join(', ')}${values.length > limit ? ' …' : ''}`;
}

/** Check a four-language message dictionary (inline SFC block or external module). */
function checkMessageDict(dict, label, root, inlineKeys, issues) {
  const missingLocales = LOCALES.filter(lang => !(lang in dict));
  if (missingLocales.length) issues.push(`${label}: missing locales ${missingLocales.join(', ')}`);

  const reference = flattenKeys(dict[REFERENCE_LOCALE] ?? {});
  for (const lang of LOCALES) {
    const keys = flattenKeys(dict[lang] ?? {});
    for (const key of keys) inlineKeys.add(key);
    if (lang === REFERENCE_LOCALE) continue;
    const missing = [...reference].filter(key => !keys.has(key));
    const extra = [...keys].filter(key => !reference.has(key));
    if (missing.length || extra.length) {
      issues.push(`${label} ${lang}: key parity mismatch (missing ${missing.length}, extra ${extra.length})`);
    }
  }

  for (const lang of LOCALES) {
    for (const leaf of flattenLeaves(dict[lang] ?? {})) {
      if (lang === 'en') {
        const runs = cjkRunsIn(leaf.value);
        if (runs.length) issues.push(`${label} en ${leaf.path}: CJK in English value: ${runs.join(' ')}`);
      } else if (lang === 'ja' || lang === 'ko') {
        const offenders = simplifiedOnlyIn(leaf.value, root);
        if (offenders.length) {
          issues.push(`${label} ${lang} ${leaf.path}: Simplified-only characters: ${offenders.join('')}`);
        }
      }
    }
  }
}

/**
 * Run the unified i18n gate.
 * @param root Client package root (defaults to process.cwd()).
 * @returns Issues and summary stats; empty issues means the gate passes.
 */
export function inspectI18nAlignment({ root = process.cwd() } = {}) {
  const issues = [];
  const localeDir = path.join(root, 'app/i18n/locales');
  const dicts = Object.fromEntries(LOCALES.map(lang => [lang, readJson(path.join(localeDir, `${lang}.json`))]));
  const keysByLocale = Object.fromEntries(LOCALES.map(lang => [lang, flattenKeys(dicts[lang])]));
  const referenceKeys = keysByLocale[REFERENCE_LOCALE];
  const referencePlaceholders = placeholdersOf(dicts[REFERENCE_LOCALE]);
  const referenceNamespaces = Object.keys(dicts[REFERENCE_LOCALE]).sort();

  // 1a. central locale key parity.
  for (const lang of LOCALES) {
    if (lang === REFERENCE_LOCALE) continue;
    const missing = [...referenceKeys].filter(key => !keysByLocale[lang].has(key));
    const extra = [...keysByLocale[lang]].filter(key => !referenceKeys.has(key));
    if (missing.length) issues.push(`${lang}.json missing keys (${missing.length}): ${list(missing)}`);
    if (extra.length) issues.push(`${lang}.json extra keys (${extra.length}): ${list(extra)}`);
  }

  // 1b. interpolation placeholders must line up with the reference locale.
  for (const lang of LOCALES) {
    if (lang === REFERENCE_LOCALE) continue;
    const placeholders = placeholdersOf(dicts[lang]);
    for (const [key, expected] of referencePlaceholders) {
      const actual = placeholders.get(key);
      if (!actual) continue; // key parity already reports the missing leaf
      if (!sameSet(expected, actual)) {
        issues.push(
          `${lang}.json placeholder mismatch at ${key}: expected {${list([...expected].sort())}}, got {${list([...actual].sort())}}`
        );
      }
    }
  }

  // 1c. root namespace parity.
  for (const lang of LOCALES) {
    if (lang === REFERENCE_LOCALE) continue;
    const namespaces = Object.keys(dicts[lang]).sort();
    if (namespaces.join('\n') !== referenceNamespaces.join('\n')) {
      issues.push(
        `${lang}.json root namespaces differ: expected ${list(referenceNamespaces)}, got ${list(namespaces)}`
      );
    }
  }

  // 2. central values must be in the right language.
  for (const lang of LOCALES) {
    for (const leaf of flattenLeaves(dicts[lang])) {
      if (lang === 'en') {
        const runs = cjkRunsIn(leaf.value);
        if (runs.length) issues.push(`en.json ${leaf.path}: CJK in English value: ${runs.join(' ')}`);
      } else if (lang === 'ja' || lang === 'ko') {
        const offenders = simplifiedOnlyIn(leaf.value, root);
        if (offenders.length)
          issues.push(`${lang}.json ${leaf.path}: Simplified-only characters: ${offenders.join('')}`);
      }
    }
  }

  // 3. SFC blocks and external component message modules: four languages,
  // key parity and right-language values.
  const componentDir = path.join(root, 'app/i18n/locales/components');
  const componentModules = existsSync(componentDir)
    ? readdirSync(componentDir)
        .filter(name => name.endsWith('.json'))
        .sort()
    : [];
  const componentDicts = new Map(componentModules.map(name => [name, readJson(path.join(componentDir, name))]));
  for (const [name, dict] of componentDicts) {
    checkMessageDict(dict, `app/i18n/locales/components/${name}`, root, new Set(), issues);
  }

  const vueFiles = walkVueFiles(path.join(root, 'app'));
  let staticReferences = 0;
  for (const file of vueFiles) {
    const rel = path.relative(root, file);
    const source = readFileSync(file, 'utf8');
    const blocks = parseInlineBlocks(source);
    const inlineKeys = new Set();

    blocks.forEach((block, index) => {
      checkMessageDict(block, `${rel} block #${index + 1}`, root, inlineKeys, issues);
    });

    for (const match of source.matchAll(COMPONENT_MESSAGE_RE)) {
      const name = match[1];
      if (!componentDicts.has(name)) {
        issues.push(`${rel}: imported component message module not found: ${name}`);
        continue;
      }
      const dict = componentDicts.get(name);
      for (const lang of LOCALES) {
        for (const key of flattenKeys(dict[lang] ?? {})) inlineKeys.add(key);
      }
    }

    // 4. static key resolution: union of the old t()/tm() test and the
    // safeT()/$t() additions, now always enforced.
    for (const key of staticKeysOf(source)) {
      staticReferences += 1;
      const inAllCentral = LOCALES.every(lang => keysByLocale[lang].has(key));
      if (!inAllCentral && !inlineKeys.has(key)) issues.push(`${rel}: unresolved static key ${key}`);
    }
  }

  return {
    issues,
    stats: {
      locales: LOCALES.length,
      centralKeys: referenceKeys.size,
      componentModules: componentModules.length,
      sfcFiles: vueFiles.length,
      staticReferences
    }
  };
}
