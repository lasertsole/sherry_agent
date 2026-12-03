#!/usr/bin/env node
/**
 * i18n alignment guard — checks the four central locale files stay in sync,
 * SFC <i18n lang="json"> blocks declare all four languages, and (with
 * --strict) every static t()/tm()/safeT() key resolves.
 *
 * Run from client/:   node scripts/check-i18n-align.mjs [--strict]
 *
 * Mirrors the regex/scope of app/composables/__tests__/i18nBlocks.test.ts so
 * the pre-commit gate and the vitest gate agree on what a "key reference" is:
 * a lookbehind rejects method-name false positives (emit('send'), ...) and
 * only quoted literal keys are checked (dynamic keys are out of scope).
 */
import { readdirSync, readFileSync, statSync } from 'node:fs';
import path from 'node:path';

const LOCALES = ['en', 'zh', 'ja', 'ko'];
const ROOT = process.cwd();
const LOCALE_DIR = path.join(ROOT, 'app/i18n/locales');
const APP_DIR = path.join(ROOT, 'app');
const STRICT = process.argv.includes('--strict');

/** Flatten a nested dict into dot-path leaf keys. */
function flattenKeys(obj, prefix = '', out = new Set()) {
  for (const [key, value] of Object.entries(obj ?? {})) {
    const keyPath = prefix ? `${prefix}.${key}` : key;
    if (value !== null && typeof value === 'object' && !Array.isArray(value)) {
      flattenKeys(value, keyPath, out);
    } else {
      out.add(keyPath);
    }
  }
  return out;
}

function loadLocale(lang) {
  return flattenKeys(JSON.parse(readFileSync(path.join(LOCALE_DIR, `${lang}.json`), 'utf8')));
}

function walkVueFiles(dir, files = []) {
  for (const name of readdirSync(dir)) {
    const full = path.join(dir, name);
    if (statSync(full).isDirectory()) walkVueFiles(full, files);
    else if (full.endsWith('.vue')) files.push(full);
  }
  return files;
}

const I18N_BLOCK_RE = /<i18n[^>]*lang="json"[^>]*>\s*([\s\S]*?)\s*<\/i18n>/g;
function parseInlineBlocks(source) {
  return [...source.matchAll(I18N_BLOCK_RE)].map(block => JSON.parse(block[1]));
}

// Keep in sync with i18nBlocks.test.ts.
const STATIC_KEY_RES = [
  /(?<![A-Za-z0-9_])t\(\s*['"]([A-Za-z0-9_.-]+)['"]/g,
  /(?<![A-Za-z0-9_])(?:tm|safeT|\$t)\(\s*['"]([A-Za-z0-9_.-]+)['"]/g
];
function staticKeysOf(source) {
  return STATIC_KEY_RES.flatMap(re => [...source.matchAll(re)].map(m => m[1]));
}

const rel = file => path.relative(ROOT, file);
let failed = false;

// --- check 1: central locale files share the exact same key set -------------
const localeKeys = Object.fromEntries(LOCALES.map(lang => [lang, loadLocale(lang)]));
const enKeys = localeKeys.en;
const localeErrors = [];
for (const lang of LOCALES.slice(1)) {
  const missing = [...enKeys].filter(k => !localeKeys[lang].has(k));
  const extra = [...localeKeys[lang]].filter(k => !enKeys.has(k));
  if (missing.length || extra.length) localeErrors.push({ lang, missing, extra });
}
if (localeErrors.length) {
  failed = true;
  console.error('✗ locale alignment failed:');
  for (const { lang, missing, extra } of localeErrors) {
    if (missing.length) {
      console.error(
        `  ${lang}.json missing (${missing.length}): ${missing.slice(0, 20).join(', ')}${missing.length > 20 ? ' …' : ''}`
      );
    }
    if (extra.length) {
      console.error(
        `  ${lang}.json extra (${extra.length}): ${extra.slice(0, 20).join(', ')}${extra.length > 20 ? ' …' : ''}`
      );
    }
  }
}

// --- check 2: every <i18n> block declares all four languages ---------------
const vueFiles = walkVueFiles(APP_DIR);
const blockErrors = [];
for (const file of vueFiles) {
  const source = readFileSync(file, 'utf8');
  parseInlineBlocks(source).forEach((block, index) => {
    const missing = LOCALES.filter(lang => !(lang in block));
    if (missing.length) blockErrors.push({ file: rel(file), index, missing });
    // Same four-language key parity the vitest gate enforces.
    const reference = flattenKeys(block.en ?? {});
    for (const lang of LOCALES.slice(1)) {
      const keys = flattenKeys(block[lang] ?? {});
      const blockMissing = [...reference].filter(k => !keys.has(k));
      const blockExtra = [...keys].filter(k => !reference.has(k));
      if (blockMissing.length || blockExtra.length) {
        blockErrors.push({
          file: rel(file),
          index,
          missing: [`${lang} key parity (missing ${blockMissing.length}, extra ${blockExtra.length})`]
        });
      }
    }
  });
}
if (blockErrors.length) {
  failed = true;
  console.error('✗ <i18n> block language coverage failed:');
  for (const { file, index, missing } of blockErrors) {
    console.error(`  ${file} block #${index + 1}: ${missing.join(', ')}`);
  }
}

// --- check 3 (--strict only): static key references resolve ----------------
if (STRICT) {
  const allLocaleKeys = new Set([...enKeys, ...LOCALES.flatMap(l => [...localeKeys[l]])]);
  const coverageErrors = [];
  for (const file of vueFiles) {
    const source = readFileSync(file, 'utf8');
    const inlineKeys = new Set(
      parseInlineBlocks(source).flatMap(block => LOCALES.flatMap(lang => [...flattenKeys(block[lang] ?? {})]))
    );
    for (const key of staticKeysOf(source)) {
      if (!allLocaleKeys.has(key) && !inlineKeys.has(key)) coverageErrors.push({ file: rel(file), key });
    }
  }
  if (coverageErrors.length) {
    failed = true;
    console.error(`✗ missing translation keys (${coverageErrors.length}):`);
    for (const { file, key } of coverageErrors.slice(0, 50)) console.error(`  ${file}: ${key}`);
    if (coverageErrors.length > 50) console.error(`  … and ${coverageErrors.length - 50} more`);
  }
}

if (failed) {
  console.error('\ni18n alignment check FAILED. Fix the above before committing.');
  process.exit(1);
}
console.log(
  `✓ i18n alignment passed (${LOCALES.length} locales, ${enKeys.size} keys, ${vueFiles.length} SFCs${STRICT ? ', strict' : ''})`
);
