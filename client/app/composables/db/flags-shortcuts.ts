/**
 * Dexie cache domain: flags shortcuts.
 * @module db/flags-shortcuts
 */
import { db } from './schema';
import type { ShortcutRow } from './schema';

/**
 * Read one app flag (undefined when it was never written).
 * @param key Flag name.
 */
export async function readAppFlag(key: string): Promise<unknown> {
  const row = await db.appFlags.get(key);
  return row?.value;
}

/**
 * Write one app flag (upsert).
 * @param key Flag name.
 * @param value Any JSON-serializable value.
 */
export async function writeAppFlag(key: string, value: unknown): Promise<void> {
  await db.appFlags.put({ key, value });
}

/**
 * Every persisted shortcut override (the settings panel / the boot loader read
 * them through this wrapper: composables must not import the singleton).
 */
export async function readShortcutRows(): Promise<ShortcutRow[]> {
  return await db.shortcuts.toArray();
}

/**
 * Upsert one shortcut override.
 * @param row The shortcut id and its JSON-encoded combination.
 */
export async function writeShortcutRow(row: ShortcutRow): Promise<void> {
  await db.shortcuts.put(row);
}

/**
 * Drop one shortcut override (the binding falls back to its built-in default).
 * @param id Shortcut id.
 */
export async function deleteShortcutRow(id: string): Promise<void> {
  await db.shortcuts.delete(id);
}
