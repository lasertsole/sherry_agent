/**
 * Structural FSM coverage recorder for Vitest matrix suites.
 *
 * V8 coverage reports executed lines/branches, not semantic
 * `(from, to)` / `(s0, s1, s2)` paths, so matrix tests record their own
 * structured shard and the CI ratchet compares those shards with a baseline.
 */
import { mkdirSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

// Vitest runs with `client/` as its cwd in both local and CI invocations.
const REPO_ROOT = join(process.cwd(), '..');

type Transition = readonly [from: string, to: string];
type Pair = readonly [s0: string, s1: string, s2: string];
type EventPath = readonly [state: string, event: string, next: string];

interface Coverage {
  states: Set<string>;
  transitions: Set<string>;
  pairs: Set<string>;
  events: Set<string>;
}

const registry = new Map<string, Coverage>();

function key(fsm: string, lane?: string): string {
  return lane ? `${fsm}[${lane}]` : fsm;
}

function coverageFor(fsm: string, lane?: string): Coverage {
  const id = key(fsm, lane);
  let coverage = registry.get(id);
  if (!coverage) {
    coverage = { states: new Set(), transitions: new Set(), pairs: new Set(), events: new Set() };
    registry.set(id, coverage);
  }
  return coverage;
}

export function recordFsmState(fsm: string, state: string, lane?: string): void {
  coverageFor(fsm, lane).states.add(String(state));
}

export function recordFsm(
  fsm: string,
  from: string,
  to: string,
  options: { event?: string; previous?: string; lane?: string } = {}
): void {
  const coverage = coverageFor(fsm, options.lane);
  const fromS = String(from);
  const toS = String(to);
  coverage.states.add(toS);
  coverage.transitions.add(JSON.stringify([fromS, toS]));
  if (options.previous !== undefined) {
    coverage.pairs.add(JSON.stringify([String(options.previous), fromS, toS]));
  }
  if (options.event !== undefined) {
    coverage.events.add(JSON.stringify([fromS, String(options.event), toS]));
  }
}

export function assertFsmCovered(
  fsm: string,
  expected: {
    states?: readonly string[];
    transitions?: readonly Transition[];
    pairs?: readonly Pair[];
    events?: readonly EventPath[];
    lane?: string;
  }
): void {
  const coverage = coverageFor(fsm, expected.lane);
  const checks: Array<[string, readonly unknown[], Set<string>]> = [
    ['states', expected.states ?? [], coverage.states],
    ['transitions', (expected.transitions ?? []).map(item => JSON.stringify(item)), coverage.transitions],
    ['pairs', (expected.pairs ?? []).map(item => JSON.stringify(item)), coverage.pairs],
    ['events', (expected.events ?? []).map(item => JSON.stringify(item)), coverage.events]
  ];
  for (const [dimension, values, actual] of checks) {
    const missing = values.filter(value => !actual.has(String(value)));
    if (missing.length) {
      throw new Error(`${fsm} ${dimension} missing coverage: ${missing.join(', ')}`);
    }
  }
}

export function exhaustPairs(states: readonly string[]): Pair[] {
  const pairs: Pair[] = [];
  for (const a of states) for (const b of states) pairs.push([a, b]);
  return pairs;
}

export function exhaustTriples(states: readonly string[]): Pair[] {
  const triples: Pair[] = [];
  for (const a of states) for (const b of states) for (const c of states) triples.push([a, b, c]);
  return triples;
}

export function writeFsmCoverageShard(): void {
  if (!registry.size) return;
  const fsms: Record<string, Record<string, { covered: number }>> = {};
  for (const [name, coverage] of registry.entries()) {
    fsms[name] = {
      states: { covered: coverage.states.size },
      transitions: { covered: coverage.transitions.size },
      pairs: { covered: coverage.pairs.size },
      events: { covered: coverage.events.size }
    };
  }
  const outputDir = process.env.FSM_COVERAGE_OUTPUT_DIR ?? join(REPO_ROOT, 'temp', 'fsm-coverage');
  mkdirSync(outputDir, { recursive: true });
  const suffix = `${process.pid}-${Date.now().toString(36)}`;
  const output = join(outputDir, `frontend-${suffix}.json`);
  writeFileSync(output, `${JSON.stringify({ schema: 1, side: 'frontend', shard: suffix, fsms }, null, 2)}\n`, 'utf8');
}
