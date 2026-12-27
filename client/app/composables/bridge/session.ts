/**
 * Session-scoped bridge calls, grouped by domain and re-exported from one
 * stable specifier so Nuxt auto-imports and test mocks stay unchanged.
 * Explicit re-exports (not `export *`) keep unimport's symbol source pinned
 * to this facade module, matching `vi.mock` targets in unit tests.
 */
export type { ExpertSnapshot, SubagentRun } from './session-crud';
export {
  clearSession,
  createSessionFromExpert,
  deleteSubagentRunSubtree,
  fetchSubagentRunSubtree,
  fetchSubagentRuns,
  getExpertSnapshot,
  getHistory,
  steerSubagentRun
} from './session-crud';
// CreateSideChatOptions / CreatedSideChat / SessionBranchLink stay local to
// session-side-chat.ts (no external consumer; re-exporting would trip knip).
export {
  createSideChat,
  deleteSideChat,
  fetchSessionLink,
  listSideChatChildren,
  listSideChatLinks
} from './session-side-chat';
export type {
  AccessMode,
  CustomThinkingMapping,
  SessionModelOverride,
  SessionModelProfile,
  ThinkingLevel,
  ThinkingMode,
  ThinkingValue
} from './session-settings';
export {
  fetchAccessMode,
  fetchCustomThinkingMapping,
  fetchSessionModel,
  fetchThinkingState,
  fetchTurnState,
  setAccessMode,
  setCustomThinkingMapping,
  setSessionModel,
  setThinkingValue
} from './session-settings';
export type { ContextInspect, ContextUsage, SearchBackend, SearchBackendState } from './session-search';
export { fetchContextInspect, fetchContextUsage, fetchSearchBackend, setSearchBackend } from './session-search';
export type { ProjectDirectoryState, TokenBudgetState } from './session-project';
export {
  ProjectSwitchBlockedError,
  fetchProjectDirectory,
  fetchTokenBudget,
  resetTokenBudgetUsage,
  setProjectDirectory,
  setTokenBudgetCap
} from './session-project';
export type { TrajectoryEvent } from './session-trajectory';
export { fetchTrajectory } from './session-trajectory';
