/**
 * Dexie cache domain: persona presets.
 * @module db/persona-presets
 */
import { db } from './schema';
import type { SessionModelProfile } from '../bridge/session';
import type { AgentConfig, PersonaPreset, PresetCharacter } from './schema';

/**
 * List all persona presets, sorted by `createdAt` ascending (oldest first).
 *
 * @returns Array of persona presets in creation order
 */
export async function listPersonaPresets(): Promise<PersonaPreset[]> {
  return await db.personaPresets.orderBy('createdAt').toArray();
}

/**
 * Read one persona preset by its id (returns `undefined` when no record exists).
 *
 * @param id Persona preset id (Dexie auto-increment primary key)
 */
export async function getPersonaPreset(id: number): Promise<PersonaPreset | undefined> {
  return await db.personaPresets.get(id);
}

/**
 * Find a persona preset by name (trim + case-insensitive comparison against every row).
 *
 * Dexie indexes are case-sensitive, so name uniqueness must be validated at the
 * application layer: the given name and every stored name are compared as
 * `name.trim().toLowerCase()`.
 *
 * @param name Name to look up (compared after trim, case-insensitively)
 */
export async function findPersonaPresetByName(name: string): Promise<PersonaPreset | undefined> {
  const target = name.trim().toLowerCase();
  const rows = await db.personaPresets.toArray();
  return rows.find(row => row.name.trim().toLowerCase() === target);
}

/**
 * Create a persona preset with a unique name and return its new id.
 *
 * The name is stored trimmed (original case kept). Duplicate detection runs first via
 * {@link findPersonaPresetByName} (trim + case-insensitive); on a duplicate an `Error`
 * whose message contains "duplicate" is thrown, so callers can distinguish it from
 * infrastructure failures.
 *
 * @param name    Preset display name (stored trimmed)
 * @param content Persona file contents keyed by 'SOUL.md' / 'USER.md'
 * @param character Character display info (both role names + avatars) to store with the preset
 * @param agent
 * @param mainModel Main-agent model choice (null = follow the environment config)
 * @returns       Auto-increment id of the newly created preset
 */
export async function createPersonaPreset(
  name: string,
  content: Record<string, string>,
  character?: PresetCharacter,
  agent?: AgentConfig,
  mainModel?: SessionModelProfile | null
): Promise<number> {
  const trimmedName = name.trim();
  const existing = await findPersonaPresetByName(trimmedName);
  if (existing) {
    throw new Error(`Persona preset name duplicate: "${trimmedName}"`);
  }
  const now = Date.now();
  return await db.personaPresets.add({
    name: trimmedName,
    content,
    character,
    agent,
    main_model: mainModel,
    createdAt: now,
    updatedAt: now
  });
}

/**
 * Overwrite a persona preset's content ("direct overwrite" semantics).
 *
 * Only `content`, `character` and `updatedAt` are written — the preset's `name` is
 * never changed (the name stays the identity of the preset; renaming is not supported).
 *
 * @param id      Persona preset id
 * @param content New persona file contents (keyed by 'SOUL.md' / 'USER.md')
 * @param character Character display info to store with the preset
 * @param agent
 * @param mainModel Main-agent model choice (null = follow the environment config)
 */
export async function updatePersonaPreset(
  id: number,
  content: Record<string, string>,
  character?: PresetCharacter,
  agent?: AgentConfig,
  mainModel?: SessionModelProfile | null
): Promise<void> {
  await db.personaPresets.update(id, {
    content,
    character,
    agent,
    main_model: mainModel,
    updatedAt: Date.now()
  });
}

/**
 * Delete a persona preset by its id.
 *
 * @param id Persona preset id
 */
export async function deletePersonaPreset(id: number): Promise<void> {
  await db.personaPresets.delete(id);
}
