/**
 * Dexie cache domain: character.
 * @module db/character
 */
import { db } from './schema';
import type { CachedCharacter } from './schema';

/**
 * Write (cache / overwrite) a session's character display info snapshot.
 *
 * @param char Character info containing `session_id` (a real session ID or `GLOBAL_SESSION_KEY`)
 */
export async function cacheCharacter(char: CachedCharacter): Promise<void> {
  await db.character.put(char);
}

/**
 * Read a session's character display info snapshot (returns `undefined` when no record exists).
 *
 * @param sessionId Session ID or `GLOBAL_SESSION_KEY`
 */
export async function readCachedCharacter(sessionId: string): Promise<CachedCharacter | undefined> {
  return await db.character.get(sessionId);
}

/**
 * Clear a session's character display info snapshot (cleaned up when the session is deleted).
 *
 * @param sessionId Session ID (a real session; should not be `GLOBAL_SESSION_KEY`)
 */
export async function clearCachedCharacter(sessionId: string): Promise<void> {
  await db.character.delete(sessionId);
}
