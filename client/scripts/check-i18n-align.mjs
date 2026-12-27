#!/usr/bin/env node
/**
 * CLI entry point for the unified i18n alignment gate.
 *
 * Run from client/:   node scripts/check-i18n-align.mjs
 * The rule implementation lives in i18n-align-core.mjs, shared with vitest.
 */
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { inspectI18nAlignment } from './i18n-align-core.mjs';

// Resolve the client package root from this file, so the CLI also works when
// invoked by absolute path from outside client/.
const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const { issues, stats } = inspectI18nAlignment({ root });

if (issues.length) {
  console.error(`✗ i18n alignment failed (${issues.length} issue${issues.length === 1 ? '' : 's'}):`);
  for (const issue of issues.slice(0, 80)) console.error(`  ${issue}`);
  if (issues.length > 80) console.error(`  … and ${issues.length - 80} more`);
  process.exit(1);
}

console.log(
  `✓ i18n alignment passed (${stats.locales} locales, ${stats.centralKeys} keys, ` +
    `${stats.sfcFiles} SFCs, ${stats.staticReferences} static refs)`
);
