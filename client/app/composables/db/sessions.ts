/**
 * Dexie cache domain: sessions.
 * @module db/sessions
 */
import { db } from './schema';
import type { CachedSessionMeta, SessionPresetBinding } from './schema';

/**
 * Write (cache / overwrite) a local session placeholder entry.
 *
 * When an empty session is created (no messages sent yet) the server has no record; this
 * table keeps it alive across refreshes / restarts.
 *
 * @param meta Session placeholder entry (`id` is the session ID)
 */
export async function cacheSessionMeta(meta: CachedSessionMeta): Promise<void> {
  await db.sessions.put(meta);
}

/**
 * Read all session placeholder entries from the local cache, sorted by `updatedAt` descending (newest first).
 *
 * @returns Locally cached session placeholder entries
 */
export async function readCachedSessionMetaList(): Promise<CachedSessionMeta[]> {
  const list = await db.sessions.toArray();
  return list.sort((a, b) => b.updatedAt - a.updatedAt);
}

/**
 * Delete a session's placeholder entry from the local cache (cleaned up when the session is deleted;
 * no need to keep the placeholder once a server-side record exists).
 *
 * @param sessionId Session ID
 */
export async function clearCachedSessionMeta(sessionId: string): Promise<void> {
  await db.sessions.delete(sessionId);
}

/**
 * Write (cache / overwrite) a session's persona preset binding.
 *
 * @param binding Binding entry (`session_id` is the primary key)
 */
export async function cacheSessionPreset(binding: SessionPresetBinding): Promise<void> {
  await db.sessionPresets.put(binding);
}

/**
 * Read a session's persona preset binding (returns `undefined` when none exists).
 *
 * @param sessionId Session ID
 */
export async function readCachedSessionPreset(sessionId: string): Promise<SessionPresetBinding | undefined> {
  const binding = await db.sessionPresets.get(sessionId);
  if (!binding) return undefined;
  // Sessions created before the persona removal may still be bound to 'sherry'.
  // Map them to the sole built-in so the preset viewer never shows a dead id.
  if (binding.preset_id === 'sherry') {
    return { ...binding, preset_id: 'pure', preset_name: '' };
  }
  return binding;
}

/**
 * Clear a session's persona preset binding (cleaned up when the session is deleted).
 *
 * @param sessionId Session ID
 */
export async function clearCachedSessionPreset(sessionId: string): Promise<void> {
  await db.sessionPresets.delete(sessionId);
}

/**
 * Write (overwrite) a session's custom-title override.
 *
 * Called when the user renames a session inline in the left-hand list: the custom title is
 * persisted independently to the `sessionTitles` table, overrides the server-derived title
 * (the last user message) when loading the list, and is matchable by keyword filters.
 *
 * @param id    Session ID
 * @param title Custom title
 */
export async function saveSessionTitleOverride(id: string, title: string): Promise<void> {
  await db.sessionTitles.put({ id, title, updatedAt: Date.now() });
}

/**
 * Read all sessions' custom-title overrides.
 *
 * @returns Mapping of `session ID → custom title` (an empty Map when there are no rename records)
 */
export async function readSessionTitleOverrides(): Promise<Map<string, string>> {
  const rows = await db.sessionTitles.toArray();
  return new Map(rows.map(r => [r.id, r.title]));
}

/**
 * Delete a session's custom-title override (cleaned up when the session is deleted)
 *
 * @param id Session ID
 */
export async function clearSessionTitleOverride(id: string): Promise<void> {
  await db.sessionTitles.delete(id);
}
