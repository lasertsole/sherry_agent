/**
 * Dexie cache domain: background.
 * @module db/background
 */
import { db } from './schema';
import { GLOBAL_SESSION_KEY } from './schema';

/**
 * Write (overwrite) the global chat-area background image.
 *
 * @param backgroundUrl Background image base64 data URL (`data:image/...;base64,...`); empty string clears the background
 * @param backgroundOpacity Overlay opacity (0-100)
 */
export async function saveBackground(backgroundUrl: string, backgroundOpacity: number): Promise<void> {
  await db.background.put({
    session_id: GLOBAL_SESSION_KEY,
    backgroundUrl,
    backgroundOpacity
  });
}

/**
 * Read the global chat-area background config (returns `undefined` when not set).
 *
 * @returns Background config `{ backgroundUrl, backgroundOpacity }`; returns undefined when not set
 */
export async function readBackgroundConfig(): Promise<
  { backgroundUrl: string; backgroundOpacity: number } | undefined
> {
  const row = await db.background.get(GLOBAL_SESSION_KEY);
  if (!row?.backgroundUrl) return undefined;
  return {
    backgroundUrl: row.backgroundUrl,
    backgroundOpacity: row.backgroundOpacity ?? 0
  };
}
