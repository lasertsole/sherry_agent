/**
 * Regression test for the local ESLint rule guarding code-quality audit 2.4 / F8.
 *
 * Exported composables must declare an explicit return type; vue-tsc cannot
 * detect a missing annotation because it infers return types.
 */
import { describe, expect, it } from 'vitest';
import { Linter } from 'eslint';
import tseslint from 'typescript-eslint';

import explicitComposableReturn from '../../../eslint-rules/explicit-composable-return.mjs';

const config = [
  {
    files: ['**/*.ts'],
    languageOptions: { parser: tseslint.parser },
    plugins: {
      'sherry-composables': { rules: { 'explicit-return': explicitComposableReturn } }
    },
    rules: { 'sherry-composables/explicit-return': 'error' }
  }
];

const lint = (code: string) => new Linter().verify(code, config, 'use-sample.ts');

describe('explicit-composable-return ESLint rule', () => {
  it('accepts an exported composable with an explicit return type', () => {
    expect(lint('export function useFoo(): string { return "x"; }')).toEqual([]);
  });

  it('rejects an exported composable without an explicit return type', () => {
    const messages = lint('export function useFoo() { return "x"; }');
    expect(messages).toHaveLength(1);
    expect(messages[0]?.message).toContain('useFoo');
  });

  it('ignores internal helpers and non-composable exports', () => {
    const code = [
      'function helper() { return 1; }',
      'export function helperExport() { return 2; }',
      'export function useFoo(): number { return helper() + helperExport(); }'
    ].join('\n');
    expect(lint(code)).toEqual([]);
  });
});
