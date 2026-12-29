/**
 * Dexie cache domain: drafts.
 * @module db/drafts
 */
import { db } from './schema';
import { toRaw } from 'vue';
import { MAX_KEY, MIN_KEY } from './schema';
import type { DraftTurn } from './schema';

/**
 * Write (wholesale overwrite) a session's in-flight draft for one turn.
 *
 * On every state change (send / each tool phase / error / before persistence reconciliation)
 * the caller rewrites the row with the "current full `MessageItem[]`", achieving
 * "cache on every step".
 *
 * @param draft The whole-turn draft to persist (keyed by `session_id` and `turn_num`; entries in
 *              `.messages` keep their local negative temporary ids so reconciliation can match
 *              and replace them by content)
 */
export async function saveDraftTurn(draft: DraftTurn): Promise<void> {
  // Deep copy: callers pass elements straight from Vue reactive refs; after ref unwrapping they
  // are reactive Proxies (including nested images/audios/videos/toolArgs). The structured-clone
  // serializer REJECTS Proxies with DataCloneError (it does not read through them), so toRaw()
  // unwraps the reactive proxy first — reactivity wraps lazily, so the raw target's nested
  // objects are already raw. MessageItem only contains clone-unsupported-free, JSON-compatible
  // fields (no Date/Function/Blob), so structuredClone deep-copies the whole tree; it also
  // prevents later streaming mutations from polluting the already-persisted draft.
  await db.drafts.put(structuredClone(toRaw(draft)));
}

/**
 * Read all in-flight draft turns of a session from the local cache, sorted by `turn_num` ascending.
 *
 * The compound primary key `[session_id+turn_num]` returns the session's drafts in turn order;
 * `turn_num` shares the same source as live messages (positive turn numbers), so reconciliation
 * can match directly on `session_id + turn_num + role + content` and replace negative-temporary-id
 * rows, achieving deduplication.
 *
 * @param sessionId Session ID
 * @returns         Array of the session's unfinished draft turns (empty array means no drafts)
 */
export async function readDraftTurns(sessionId: string): Promise<DraftTurn[]> {
  return await db.drafts.where('[session_id+turn_num]').between([sessionId, MIN_KEY], [sessionId, MAX_KEY]).toArray();
}

/**
 * Clear a session's in-flight draft for one turn.
 *
 * Called after the server persists successfully (reconciled via onDone or re-fetching history)
 * or after the user actively stops / clears it, preventing drafts and persisted messages from
 * being rendered twice.
 *
 * @param sessionId Session ID
 * @param turnNum   The matched draft turn (positive turn number from the same source as live messages)
 */
export async function clearDraftTurn(sessionId: string, turnNum: number): Promise<void> {
  await db.drafts.delete([sessionId, turnNum]);
}

/**
 * Clear all in-flight draft turns of a session from the local cache.
 *
 * Cleaned up when the session is deleted, preventing orphan drafts from incorrectly
 * rehydrating after a session with the same id is recreated.
 *
 * @param sessionId Session ID
 */
export async function clearDraftSession(sessionId: string): Promise<void> {
  await db.drafts.where('session_id').equals(sessionId).delete();
}
