/**
 * Dexie cache domain: subagent runs.
 * @module db/subagent-runs
 */
import { db } from './schema';
import type { CachedSubagentRun } from './schema';

/**
 * Write one (or more) subagent run records into the local cache (deduplicated by `run_id`, overwrites supported too).
 *
 * Both the real-time events from `/subagents/ws` and the gap-filling `GET /subagents/runs`
 * calls go through this function, making IndexedDB the authoritative local data source for
 * the background task list.
 *
 * @param runs Subagent run records to cache (a single entry or an array)
 */
export async function cacheSubagentRuns(runs: CachedSubagentRun[]): Promise<void> {
  if (!runs || runs.length === 0) return;
  await db.subagentRuns.bulkPut(runs);
}

/**
 * Read all subagent run records from the local cache, sorted by spawn time descending (newest first).
 *
 * The result is sorted descending using the ordering implied by each record's `run_id`
 * (backend run_ids increase monotonically), so the UI can render the non-real-time task
 * list directly from the cache.
 *
 * @returns Array of locally cached subagent run records (empty array means no records)
 */
export async function readCachedSubagentRuns(): Promise<CachedSubagentRun[]> {
  const list = await db.subagentRuns.toArray();
  // run_id is the backend's incrementing sequence number; sorting numerically descending gives newest-first
  return list.sort((a, b) => {
    const an = Number(a.run_id);
    const bn = Number(b.run_id);
    if (Number.isFinite(an) && Number.isFinite(bn)) return bn - an;
    // Fall back to literal comparison for non-numeric ids (descending lexicographic order)
    return String(b.run_id) < String(a.run_id) ? -1 : 1;
  });
}

/**
 * Delete the subagent run records with the given `run_id`s from the local cache.
 *
 * Used for batch deletion in "background tasks": after the backend deletes a subtree
 * (root + descendants), the frontend deletes the corresponding records in Dexie/IndexedDB
 * based on that, fully cleaning the cache.
 *
 * @param runIds Array of run_ids to delete (including the root node and all its descendants)
 */
export async function deleteCachedSubagentRuns(runIds: string[]): Promise<void> {
  if (!runIds || runIds.length === 0) return;
  await db.subagentRuns.bulkDelete(runIds);
}

/**
 * Clear all subagent run records from the local cache.
 *
 * When the backend data is wiped (e.g. rebuilding the repository), the frontend uses this
 * to clear stale cache and avoid rendering zombie records.
 */
export async function clearCachedSubagentRuns(): Promise<void> {
  await db.subagentRuns.clear();
}
