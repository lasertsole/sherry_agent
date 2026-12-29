/**
 * Recovery-coverage shard writer (frontend half of the ratchet).
 *
 * Recovery tests call `cover(cell, ...)` after asserting the behavior; the
 * recovery setup file writes one shard per Vitest worker at teardown. The gate
 * (`scripts/checks/check_recovery_coverage.py`) merges backend + frontend
 * shards and compares them with the checked-in baseline.
 */
import { mkdirSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

const REPO_ROOT = join(__dirname, '..', '..', '..', '..', '..');

type CellMeta = {
  layer: 'backend' | 'frontend';
  fault: string;
  expected: string;
  [key: string]: unknown;
};

const cells = new Map<string, CellMeta>();

export function cover(cell: string, meta: CellMeta): void {
  if (!cell.trim()) throw new Error('recovery cell id must be non-empty');
  const existing = cells.get(cell);
  if (existing) {
    if (existing.layer !== meta.layer || existing.fault !== meta.fault || existing.expected !== meta.expected) {
      throw new Error(`recovery cell ${cell} was recorded with different metadata`);
    }
    return;
  }
  cells.set(cell, meta);
}

export function writeRecoveryShard(): void {
  if (!cells.size) return;
  const entries: Record<string, CellMeta & { covered: number }> = {};
  for (const [cell, meta] of cells.entries()) entries[cell] = { ...meta, covered: 1 };
  const outputDir = process.env.RECOVERY_COVERAGE_OUTPUT_DIR ?? join(REPO_ROOT, 'temp', 'recovery-coverage');
  mkdirSync(outputDir, { recursive: true });
  const suffix = `${process.pid}-${Date.now().toString(36)}`;
  writeFileSync(
    join(outputDir, `frontend-${suffix}.json`),
    `${JSON.stringify({ schema: 1, side: 'frontend', shard: suffix, cells: entries }, null, 2)}\n`,
    'utf8'
  );
}
