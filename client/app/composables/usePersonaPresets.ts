import { ref } from 'vue';
import type { AgentConfig, PersonaPreset, PresetCharacter } from '@/composables/db';
import type { SessionModelProfile } from '@/composables/bridge/session';
import { logUtil } from '~/utils/log';

/**
 * Result of creating a persona preset through {@link usePersonaPresets}.
 *
 * `ok: false` + `reason: 'duplicate'` means the (trim + case-insensitive) name uniqueness
 * check failed; `reason: 'error'` covers every other (infrastructure) failure. Neither
 * case throws — the component layer decides how to surface the outcome (toasts etc.).
 */
export type PersonaPresetCreateResult = { ok: true; id: number } | { ok: false; reason: 'duplicate' | 'error' };

/**
 * Shared singleton for the AI persona preset list (module-level reactive state).
 *
 * Persona presets are a **global** (not per-session) feature: the "persona dialog" lists,
 * saves, overwrites and deletes them in Dexie's `personaPresets` table. So that "saving /
 * deleting takes effect immediately in every open view", the preset list must be a **true
 * module-level singleton** — `presets`/`loading` are declared at the module top level
 * (outside the function); every call to `usePersonaPresets()` returns a reference to the
 * **same** refs, not separate copies (same true-singleton pattern as the Pinia stores in `stores/`).
 *
 * - The first call automatically triggers one `refresh()` to fill the singleton state
 *   (fire-and-forget; later calls reuse the already-loaded list).
 * - `refresh()`: re-reads all presets from Dexie (createdAt ascending).
 * - `create(name, content)`: checks name uniqueness (trim + case-insensitive, delegated to
 *   `createPersonaPreset`), inserts, then refreshes the shared list. Never throws —
 *   duplicate names map to `{ ok: false, reason: 'duplicate' }`, any other failure to
 *   `{ ok: false, reason: 'error' }`.
 * - `update(id, content)`: overwrites one preset's content (never its name — "direct
 *   overwrite" semantics), then refreshes. Never throws — returns `false` on failure.
 * - `remove(id)`: deletes one preset by id, then refreshes. Never throws — returns
 *   `false` on failure.
 *
 * Note: none of the actions toast or touch the DOM — the component layer decides how to
 * surface success/duplicate/error outcomes.
 */

// ── Module-level shared state (the true singleton) ──
// All usePersonaPresets() callers share these same refs; changes via create/update/remove
// (each of which refreshes the list) take effect in every component immediately.
const presets = ref<PersonaPreset[]>([]);
const loading = ref(false);
/** Whether the one-time auto-refresh has been kicked off (runs once on first use) */
const presetsLoaded = ref(false);

/**
 * Module-level refresh: re-reads all presets from Dexie (createdAt ascending) into the
 * singleton state. Never throws — a local cache failure must not break the caller's flow.
 */
const refresh = async (): Promise<void> => {
  loading.value = true;
  try {
    presets.value = await listPersonaPresets();
  } catch (e) {
    logUtil.e('[usePersonaPresets] Failed to load persona presets:', e);
  } finally {
    loading.value = false;
  }
};

/**
 * Module-level create: inserts a new preset after the name-uniqueness check (delegated
 * to `createPersonaPreset`, which throws on duplicates) and refreshes the shared list on
 * success. Never throws — see {@link PersonaPresetCreateResult} for the failure mapping.
 * @param name Preset display name (must be unique)
 * @param content Field map persisted into the Dexie personaPresets table
 * @param character Character display info (role names + avatars) stored with the preset
 * @param agent
 * @param mainModel Main-agent model choice (null = follow the environment config)
 */
const create = async (
  name: string,
  content: Record<string, string>,
  character?: PresetCharacter,
  agent?: AgentConfig,
  mainModel?: SessionModelProfile | null
): Promise<PersonaPresetCreateResult> => {
  try {
    const id = await createPersonaPreset(name, content, character, agent, mainModel);
    await refresh();
    return { ok: true, id };
  } catch (e) {
    // createPersonaPreset throws an Error whose message contains "duplicate" when the
    // (trim + case-insensitive) name check fails; everything else is an infrastructure error.
    if (e instanceof Error && e.message.includes('duplicate')) {
      return { ok: false, reason: 'duplicate' };
    }
    logUtil.e('[usePersonaPresets] Failed to create persona preset:', e);
    return { ok: false, reason: 'error' };
  }
};

/**
 * Module-level update: overwrites one preset's content (never its name) and refreshes
 * the shared list on success. Never throws — returns `false` on any failure.
 * @param id Preset row id in the Dexie personaPresets table
 * @param content Field map replacing the stored content
 * @param character Character display info stored with the preset
 * @param agent
 * @param mainModel Main-agent model choice (null = follow the environment config)
 */
const update = async (
  id: number,
  content: Record<string, string>,
  character?: PresetCharacter,
  agent?: AgentConfig,
  mainModel?: SessionModelProfile | null
): Promise<boolean> => {
  try {
    await updatePersonaPreset(id, content, character, agent, mainModel);
    await refresh();
    return true;
  } catch (e) {
    logUtil.e('[usePersonaPresets] Failed to update persona preset:', e);
    return false;
  }
};

/**
 * Module-level remove: deletes one preset by id and refreshes the shared list on
 * success. Never throws — returns `false` on any failure.
 * @param id Preset row id in the Dexie personaPresets table
 */
const remove = async (id: number): Promise<boolean> => {
  try {
    await deletePersonaPreset(id);
    await refresh();
    return true;
  } catch (e) {
    logUtil.e('[usePersonaPresets] Failed to delete persona preset:', e);
    return false;
  }
};

/** Explicit return surface of usePersonaPresets(). */
type UsePersonaPresetsReturn = {
  presets: Ref<
    {
      id?: number | undefined;
      name: string;
      content: Record<string, string>;
      character?: { userName: string; userAvatar: string; aiName: string; aiAvatar: string } | undefined;
      agent?:
        | {
            subagent_models?: Record<string, SessionModelProfile | null> | undefined;
            skills?: string[] | null | undefined;
          }
        | undefined;
      main_model?:
        | {
            id: string;
            label: string;
            provider?: string | undefined;
            model: string;
            base_url?: string | undefined;
            api_key?: string | undefined;
            context_window?: string | undefined;
            max_output_tokens?: string | undefined;
          }
        | null
        | undefined;
      createdAt: number;
      updatedAt: number;
    }[],
    | PersonaPreset[]
    | {
        id?: number | undefined;
        name: string;
        content: Record<string, string>;
        character?: { userName: string; userAvatar: string; aiName: string; aiAvatar: string } | undefined;
        agent?:
          | {
              subagent_models?: Record<string, SessionModelProfile | null> | undefined;
              skills?: string[] | null | undefined;
            }
          | undefined;
        main_model?:
          | {
              id: string;
              label: string;
              provider?: string | undefined;
              model: string;
              base_url?: string | undefined;
              api_key?: string | undefined;
              context_window?: string | undefined;
              max_output_tokens?: string | undefined;
            }
          | null
          | undefined;
        createdAt: number;
        updatedAt: number;
      }[]
  >;
  loading: Ref<boolean, boolean>;
  refresh: () => Promise<void>;
  create: (
    name: string,
    content: Record<string, string>,
    character?: PresetCharacter,
    agent?: AgentConfig,
    mainModel?: SessionModelProfile | null
  ) => Promise<PersonaPresetCreateResult>;
  update: (
    id: number,
    content: Record<string, string>,
    character?: PresetCharacter,
    agent?: AgentConfig,
    mainModel?: SessionModelProfile | null
  ) => Promise<boolean>;
  remove: (id: number) => Promise<boolean>;
};

/**
 * Shared composable for the AI persona preset feature (module-level singleton, same
 * true-singleton pattern as the Pinia stores in `stores/`): every call returns references to the same
 * shared refs, plus the module-level actions.
 */
export function usePersonaPresets(): UsePersonaPresetsReturn {
  // Auto-refresh once on first use (fire-and-forget: refresh never rejects).
  if (!presetsLoaded.value) {
    presetsLoaded.value = true;
    void refresh();
  }

  return {
    presets,
    loading,
    refresh,
    create,
    update,
    remove
  };
}
