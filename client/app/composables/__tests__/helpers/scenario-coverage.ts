/**
 * Scenario-coverage shard writer (frontend half of the ratchet).
 *
 * Scenario tests call `recordScenario(id, domain)` after driving a real UI
 * flow; the setup file writes one shard per Vitest worker at teardown. The gate
 * (`scripts/checks/check_scenario_coverage.py`) merges backend + frontend
 * shards and compares them with the checked-in baseline.
 */
import { mkdirSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

const REPO_ROOT = join(__dirname, '..', '..', '..', '..', '..');

type ScenarioMeta = { domain: string; nodeids: string[] };

const cells = new Map<string, ScenarioMeta>();

export function recordScenario(cell: string, domain = 'frontend'): void {
  if (!cell.trim()) throw new Error('scenario cell id must be non-empty');
  const existing = cells.get(cell);
  if (existing) return;
  cells.set(cell, { domain, nodeids: [] });
}

export function writeScenarioShard(): void {
  if (!cells.size) return;
  const entries: Record<string, { covered: number; nodeids: string[] }> = {};
  for (const [cell, meta] of cells.entries()) {
    entries[cell] = { covered: 1, nodeids: meta.nodeids };
  }
  const outputDir = process.env.SCENARIO_COVERAGE_OUTPUT_DIR ?? join(REPO_ROOT, 'temp', 'scenario-coverage');
  mkdirSync(outputDir, { recursive: true });
  const suffix = `${process.pid}-${Date.now().toString(36)}`;
  writeFileSync(
    join(outputDir, `frontend-${suffix}.json`),
    `${JSON.stringify({ schema: 1, side: 'frontend', shard: `frontend-${suffix}`, cells: entries }, null, 2)}\n`,
    'utf8'
  );
}
