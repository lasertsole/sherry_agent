/**
 * Dexie cache domain: messages.
 * @module db/messages
 */
import { db } from './schema';
import { MAX_KEY, MIN_KEY } from './schema';
import type { CachedMessage } from './schema';

/**
 * Merge server-returned message rows into the cache (deduplicated by `id`).
 *
 * @param rows  Message records returned by the server (including the `id` field)
 * @returns     Promise, resolves when the write completes
 */
export async function cacheMessages(rows: CachedMessage[]): Promise<void> {
  if (!rows || rows.length === 0) return;
  await db.messages.bulkPut(rows);
}

/**
 * Drop cached message rows at or after `fromTurnNum` for one session.
 *
 * The message edit truncates the transcript server-side (the edited turn and
 * everything after it are deleted and re-run). Without this the Dexie cache
 * still holds the deleted rows, and `mergeDedup` re-adds them on the next
 * history load — the deleted turns would visibly come back.
 *
 * @param sessionId  Session whose tail turns are dropped.
 * @param fromTurnNum First turn to drop (inclusive).
 */
export async function clearCachedMessagesFromTurn(sessionId: string, fromTurnNum: number): Promise<void> {
  if (!sessionId || !Number.isFinite(fromTurnNum)) return;
  try {
    const keys = await db.messages
      .where('[session_id+turn_num]')
      .between([sessionId, fromTurnNum], [sessionId, MAX_KEY], true, true)
      .primaryKeys();
    if (keys.length) await db.messages.bulkDelete(keys);
  } catch {
    // Cache unavailable (private mode): the next merge is merely stale, the
    // server rows still win for ids they return.
  }
}

/**
 * A cached `turn_num` is trustworthy only when it is a real finite number.
 *
 * Rows cached by older client builds may carry a non-numeric/NaN `turn_num`;
 * IndexedDB sorts string keys after all numbers, so such rows surface at the
 * END of an index query, and a single bad value poisons numeric sort
 * comparators downstream (`a.turn_num - b.turn_num` evaluates to NaN, which
 * destabilizes the whole array order — the "history jumble" bug).
 * @param turnNum
 */
function isValidTurnNum(turnNum: unknown): turnNum is number {
  return typeof turnNum === 'number' && Number.isFinite(turnNum);
}

/**
 * Read all messages of a session from the local cache, sorted by `turn_num` ascending then `id` ascending.
 *
 * Uses a prefix query on the compound index `[session_id+turn_num]`: Dexie returns results
 * ordered ascending by the compound `(session_id, turn_num)`, avoiding a second sort in JS.
 * Rows with a non-numeric `turn_num` (poisoned by older buggy builds) are dropped so
 * downstream sorters never receive a NaN-producing value.
 *
 * @param sessionId Session ID
 * @returns         Array of the session's cached messages
 */
export async function readCachedMessages(sessionId: string): Promise<CachedMessage[]> {
  const rows = await db.messages
    .where('[session_id+turn_num]')
    .between([sessionId, MIN_KEY], [sessionId, MAX_KEY])
    .toArray();
  return rows.filter(row => isValidTurnNum(row.turn_num));
}

/**
 * Compute a session's maximum turn number in the local cache.
 *
 * The compound index `[session_id+turn_num]` returns the session's rows ordered by
 * `turn_num` ascending, so the max `turn_num` can be taken from the last record,
 * avoiding iterating all rows in JS.
 *
 * Returns `0` when the cache is empty (the backend requires `min_turn_num >= 1`;
 * the client does not send an upper bound for this value, leaving that to server logic).
 * A poisoned last row (non-numeric `turn_num`) falls back to scanning the session's
 * rows and taking the max over valid ones only.
 *
 * @param sessionId Session ID
 * @returns         Max cached turn_num (0 when nothing is cached)
 */
export async function cachedMaxTurnNum(sessionId: string): Promise<number> {
  const last = await db.messages
    .where('[session_id+turn_num]')
    .between([sessionId, MIN_KEY], [sessionId, MAX_KEY])
    .last();
  // A valid numeric last row IS the true max: IndexedDB sorts string keys after
  // all numbers, so any poisoned row would have sorted after it instead.
  if (last && isValidTurnNum(last.turn_num)) return last.turn_num;
  // Poisoned last row (or empty cache): scan and take the max over valid rows.
  const rows = await db.messages
    .where('[session_id+turn_num]')
    .between([sessionId, MIN_KEY], [sessionId, MAX_KEY])
    .toArray();
  return rows.reduce((max, row) => (isValidTurnNum(row.turn_num) && row.turn_num > max ? row.turn_num : max), 0);
}

/**
 * Clear all messages of a session from the local cache.
 *
 * @param sessionId Session ID
 */
export async function clearCachedSession(sessionId: string): Promise<void> {
  await db.messages.where('session_id').equals(sessionId).delete();
}
