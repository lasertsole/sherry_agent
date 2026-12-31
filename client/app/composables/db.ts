/**
 * Dexie history-cache data access, split by domain and re-exported from one
 * stable specifier so Nuxt auto-imports and test mocks stay unchanged.
 * Explicit re-exports (not `export *`) keep unimport's symbol source pinned
 * to this facade module, matching `vi.mock` targets in unit tests.
 */
export type {
  AgentConfig,
  AppFlag,
  BrowserVisit,
  CachedBackground,
  CachedCharacter,
  CachedMessage,
  CachedSessionMeta,
  CachedSubagentRun,
  CommandHistoryEntry,
  DraftTurn,
  PersonaPreset,
  PresetCharacter,
  SessionPresetBinding,
  SessionTitleOverride,
  ShortcutRow,
  UploadCacheRow
} from './db/schema';
export { DEFAULT_CACHED_CHARACTER, GLOBAL_SESSION_KEY, cacheDbName, db } from './db/schema';
export { deleteShortcutRow, readAppFlag, readShortcutRows, writeAppFlag, writeShortcutRow } from './db/flags-shortcuts';
export {
  cacheMessages,
  cachedMaxTurnNum,
  clearCachedMessagesFromTurn,
  clearCachedSession,
  readCachedMessages
} from './db/messages';
export { cacheCharacter, clearCachedCharacter, readCachedCharacter } from './db/character';
export {
  cacheSessionMeta,
  cacheSessionPreset,
  clearCachedSessionMeta,
  clearCachedSessionPreset,
  clearSessionTitleOverride,
  readCachedSessionMetaList,
  readCachedSessionPreset,
  readSessionTitleOverrides,
  saveSessionTitleOverride
} from './db/sessions';
export { clearDraftSession, clearDraftTurn, readDraftTurns, saveDraftTurn } from './db/drafts';
export { readBackgroundConfig, saveBackground } from './db/background';
export {
  cacheSubagentRuns,
  clearCachedSubagentRuns,
  deleteCachedSubagentRuns,
  readCachedSubagentRuns
} from './db/subagent-runs';
export {
  createPersonaPreset,
  deletePersonaPreset,
  findPersonaPresetByName,
  getPersonaPreset,
  listPersonaPresets,
  updatePersonaPreset
} from './db/persona-presets';
