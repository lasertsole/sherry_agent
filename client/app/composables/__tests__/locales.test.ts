import { describe, expect, it } from 'vitest';
import zh from '../../i18n/locales/zh.json';
import en from '../../i18n/locales/en.json';
import ja from '../../i18n/locales/ja.json';
import ko from '../../i18n/locales/ko.json';
import { cjkRunsIn, localeLeaves, simplifiedOnlyIn } from './locale-language';

type Dict = { [key: string]: unknown };

/**
 * Flattens a nested object into a list of dot-path keys, used for parity checks
 * @param obj
 * @param prefix
 */
const flatten = (obj: Dict, prefix = ''): string[] =>
  Object.keys(obj).flatMap(k => {
    const path = prefix ? `${prefix}.${k}` : k;
    const value = obj[k];
    return value !== null && typeof value === 'object' ? flatten(value as Dict, path) : [path];
  });

/**
 * Validates that interpolation placeholders ({xxx}) line up.
 * Returns the placeholder set for every leaf key.
 * @param obj
 * @param prefix
 */
const placeholdersOf = (obj: Dict, prefix = ''): Record<string, Set<string>> => {
  const result: Record<string, Set<string>> = {};
  for (const k of Object.keys(obj)) {
    const path = prefix ? `${prefix}.${k}` : k;
    const value = obj[k];
    if (value !== null && typeof value === 'object') {
      Object.assign(result, placeholdersOf(value as Dict, path));
    } else {
      const placeholders = new Set<string>();
      for (const match of String(value).matchAll(/\{(\w+)\}/g)) {
        placeholders.add(match[1]!);
      }
      result[path] = placeholders;
    }
  }
  return result;
};

describe('i18n locale parity', () => {
  const others: Dict[] = [zh, en, ja, ko];

  it('所有语言与 zh.json 拥有完全一致的 key 结构', () => {
    const zhKeys = flatten(zh as Dict).sort();
    for (const other of others) {
      expect(flatten(other).sort()).toEqual(zhKeys);
    }
  });

  it('所有语言与 zh.json 的插值占位符保持一致', () => {
    // Compute the zh map ONCE: rebuilding it per key made this O(keys²) and it
    // timed out at the 5 s default on a loaded CI runner (2026-12-01).
    const zhPlaceholders = placeholdersOf(zh as Dict);
    for (const other of others) {
      const otherPlaceholders = placeholdersOf(other as Dict);
      for (const key of Object.keys(otherPlaceholders)) {
        expect([...otherPlaceholders[key]!].sort()).toEqual([...zhPlaceholders[key]!].sort());
      }
    }
  });

  it('所有语言与 zh.json 的根命名空间保持一致', () => {
    const zhNamespaces = Object.keys(zh as Dict).sort();
    for (const other of others) {
      expect(Object.keys(other).sort()).toEqual(zhNamespaces);
    }
  });
});

/**
 * The values must be in the RIGHT language, not just present under the right
 * key: the central dictionaries are authored from the Chinese copy, so a label
 * like `config.agent.readonlyHint` shipped `菜单-预设角色` inside `en.json`
 * (live-verified 2026-10-30) while every parity test above passed.
 *
 * The Simplified-only character list is the SAME file the docs gate reads
 * (`scripts/data/simplified_chinese_only.txt`), so the two cannot drift.
 */
describe('i18n locale value language', () => {
  it('en.json 的值不含 CJK（语言名白名单除外）', () => {
    const violations = localeLeaves(en)
      .map(leaf => ({ path: leaf.path, runs: cjkRunsIn(leaf.value) }))
      .filter(entry => entry.runs.length > 0)
      .map(entry => `${entry.path}: ${entry.runs.join(' ')}`);
    expect(violations).toEqual([]);
  });

  it('ja.json / ko.json 的值不含简体中文专用字', () => {
    const violations: string[] = [];
    for (const [locale, dict] of [
      ['ja', ja],
      ['ko', ko]
    ] as const) {
      for (const leaf of localeLeaves(dict)) {
        const offenders = simplifiedOnlyIn(leaf.value);
        if (offenders.length > 0) violations.push(`${locale} ${leaf.path}: ${offenders.join('')}`);
      }
    }
    expect(violations).toEqual([]);
  });
});

describe('i18n chat.backgroundMessage (subagent-origin-tagging Task 5)', () => {
  /**
   * Resolves a dot-path against a locale dict (index-signature safe, no literal-type pitfalls)
   * @param dict
   * @param path
   */
  const keyOf = (dict: Dict, path: string): unknown =>
    path
      .split('.')
      .reduce<unknown>((node, part) => (node && typeof node === 'object' ? (node as Dict)[part] : undefined), dict);

  // Fixed copy from the plan: the muted label shown above background-task carrier cards
  it('all four locales define chat.backgroundMessage with the planned copy', () => {
    expect(keyOf(en as Dict, 'chat.backgroundMessage')).toBe('Background task');
    expect(keyOf(zh as Dict, 'chat.backgroundMessage')).toBe('后台任务');
    expect(keyOf(ja as Dict, 'chat.backgroundMessage')).toBe('バックグラウンドタスク');
    expect(keyOf(ko as Dict, 'chat.backgroundMessage')).toBe('백그라운드 작업');
  });

  // One label per injector origin: the neutral card names its source, so a gate
  // message never reads as a background task (nor as a message the user wrote).
  it('all four locales define the per-origin neutral-card labels', () => {
    const keys = ['originTaskIntent', 'originQualityGate', 'originTodoNudge', 'originProjectDir', 'originSystem'];
    const expected: Record<string, Record<string, string>> = {
      en: {
        originTaskIntent: 'Task intent',
        originQualityGate: 'Quality gate',
        originTodoNudge: 'Todo nudge',
        originProjectDir: 'Working directory',
        originSystem: 'System message'
      },
      zh: {
        originTaskIntent: '任务意图',
        originQualityGate: '质量门控',
        originTodoNudge: '待办提醒',
        originProjectDir: '项目目录切换',
        originSystem: '系统消息'
      },
      ja: {
        originTaskIntent: 'タスク意図',
        originQualityGate: '品質ゲート',
        originTodoNudge: 'TODO リマインダー',
        originProjectDir: '作業ディレクトリ',
        originSystem: 'システム メッセージ'
      },
      ko: {
        originTaskIntent: '작업 의도',
        originQualityGate: '품질 게이트',
        originTodoNudge: '할 일 알림',
        originProjectDir: '작업 디렉터리',
        originSystem: '시스템 메시지'
      }
    };
    for (const [lang, dict] of Object.entries({ en, zh, ja, ko })) {
      for (const key of keys) {
        expect(keyOf(dict as Dict, `chat.${key}`)).toBe(expected[lang]![key]);
      }
    }
  });
});
