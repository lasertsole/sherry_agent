import { describe, expect, it } from 'vitest';
import { inspectI18nAlignment } from '../../../scripts/i18n-align-core.mjs';

/**
 * One vitest entry point for the unified i18n gate. The rule implementation is
 * shared with the pre-commit CLI so "tests green" and "commit allowed" can
 * never enforce different sets of rules.
 */
describe('i18n alignment (single unified gate)', () => {
  it('passes central locales, SFC blocks and static key references', () => {
    const { issues } = inspectI18nAlignment({ root: process.cwd() });
    expect(issues).toEqual([]);
  });
});
