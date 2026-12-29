/**
 * Unified communication bridge between the Nuxt frontend and the backend.
 *
 * Facade module: the implementation lives in the per-domain `bridge/*` modules
 * (chat streaming, session/subagents, prompts, memory, heartbeat, cron, skills,
 * curator, channels, logs, health + the transport infrastructure). Nuxt only
 * auto-imports the top level of `composables/`, so every public symbol is
 * re-exported here explicitly and consumers keep importing from `~/composables/bridge`.
 *
 * Supports two runtime modes:
 * - **Tauri desktop**: IPC via `invoke()` + Tauri Events for streaming
 * - **Browser dev**: direct HTTP to the Python backend via `fetchApi()`
 *
 * All API calls go through this module so that components never
 * need to know which transport layer is active.
 *
 * @module bridge
 */

// ── Chat protocol types & constants ─────────────────────
export type {
  ChatRequest,
  AgentWsEventType,
  AgentChunkType,
  HitlInterruptData,
  HitlResponse,
  AgentWsEvent,
  OnChunkCallback,
  OnHitlCallback,
  QueuedInfo,
  OnQueuedCallback,
  OnDoneCallback,
  StreamController
} from './bridge/chat-types';
export {
  StreamInterruptedError,
  WS_RECONNECT_MAX_ATTEMPTS,
  wsReconnectDelayMs,
  WS_CONN_LOSS_EVENT
} from './bridge/chat-types';

// ── Chat streaming & transport ──────────────────────────
export type { UploadMediaKind } from './bridge/upload';
export type { ChatStreamCallbacks, TransportStrategy } from './bridge/chat';
export { TauriTransport, BrowserTransport, createTransport } from './bridge/chat';
export { sendChatMessage, streamChatMessage, stopChatMessage } from './bridge/chat';
export { sendChatMessageWs } from './bridge/ws-stream';
export type { AgentSocket, AgentSocketHandlers, QueuedAckInfo, TurnStartedInfo } from './bridge/agent-socket';
export { acquireAgentSocket, releaseAgentSocket, closeAllAgentSockets } from './bridge/agent-socket';

// ── Session & subagents ─────────────────────────────────
export type { ExpertSnapshot, SubagentRun } from './bridge/session';
export type { AgentCatalog, AgentConfigState, AgentRoleEntry } from './bridge/agent-config';
export { fetchAgentCatalog, fetchAgentConfig, setAgentConfig } from './bridge/agent-config';
export {
  clearSession,
  fetchSubagentRuns,
  fetchSubagentRunSubtree,
  deleteSubagentRunSubtree,
  steerSubagentRun,
  getHistory,
  getExpertSnapshot,
  createSessionFromExpert
} from './bridge/session';

// ── Login (auth) ────────────────────────────────────────
export type { AuthStatus, AuthUser } from './bridge/auth';
export {
  AuthRequestError,
  disableAuthRequest,
  enableAuthRequest,
  fetchAuthStatus,
  fetchMe,
  fetchWsTicket,
  loginRequest,
  logoutRequest,
  refreshRequest,
  setupAccountRequest,
  updateAccountRequest
} from './bridge/auth';

// ── Project files + system folder picker ────────────────
export type {
  ProjectTreeEntry,
  ProjectTreeLevel,
  ProjectFileContent,
  ProjectFileBlob,
  SystemDirEntry,
  SystemDirLevel
} from './bridge/project-files';
export { fetchProjectTree, fetchProjectFile, fetchProjectFileBlob, fetchSystemDirs } from './bridge/project-files';

// ── System prompt ───────────────────────────────────────
export {
  readSystemPrompt,
  readSystemPromptTemplate,
  writeSystemPrompt,
  writePresetSystemPrompt,
  updateSystemPrompt
} from './bridge/system-prompt';

// ── Memory & heartbeat ──────────────────────────────────
export { readHeartbeat, writeHeartbeat, fetchHeartbeatStatus, setHeartbeatEnabled } from './bridge/memory';
export type { HeartbeatStatus } from './bridge/memory';
export {
  archiveMemoryEntry,
  consolidateMemory,
  createMemoryEntry,
  readConsolidationStatus,
  readMemoryEntries,
  readMemorySettings,
  readMemoryStats,
  restoreMemoryEntry,
  searchMemoryEntries,
  updateMemoryEntry,
  writeMemorySettings
} from './bridge/memory-entries';
export type {
  MemoryArchiveReason,
  MemoryConsolidationTask,
  MemoryEntry,
  MemoryEntryPage,
  MemorySearchResult,
  MemorySettings,
  MemoryStats,
  MemoryTarget,
  MemoryTargetStats,
  ReadMemoryEntriesParams
} from './bridge/memory-entries';

// ── Cron (scheduled tasks) ──────────────────────────────
export type {
  CronSchedule,
  CronPayload,
  CronJobState,
  CronJob,
  CronListResponse,
  CronMutateResponse,
  CronActionResponse
} from './bridge/cron';
export { listCronJobs, addCronJob, updateCronJob, runCronJob, enableCronJob, deleteCronJob } from './bridge/cron';

// ── Skills ──────────────────────────────────────────────
export type { SkillInfo, SkillFileNode, SkillDetail, DeleteSkillResponse, PinSkillResponse } from './bridge/skills';
export {
  listSkills,
  readSkill,
  uploadSkill,
  setSkillActive,
  deleteSkill,
  pinSkill,
  scaffoldSkill
} from './bridge/skills';

// ── Asset library (central skill repository) ────────────
export type { AssetSkillInfo, AssetSkillDetail, AssetSkillVersion } from './bridge/asset-library';
export {
  listAssetSkills,
  getAssetSkill,
  sendToAssetLibrary,
  importFromAssetLibrary,
  updateSkillVersion,
  deleteAssetSkill
} from './bridge/asset-library';

// ── WASM plugins (in-process sandboxed functions) ───────
export type { WasmPluginInfo } from './bridge/wasm-plugins';
export {
  listWasmPlugins,
  uploadWasmPlugin,
  toggleWasmPlugin,
  deleteWasmPlugin,
  testWasmPlugin
} from './bridge/wasm-plugins';

// ── Curator ─────────────────────────────────────────────
export type {
  CuratorAutoTransitions,
  CuratorRunResult,
  CuratorRunResponse,
  CuratorSettings,
  CuratorSettingsUpdateResponse
} from './bridge/curator';
export { runCuratorReview, getCuratorSettings, setCuratorSettings } from './bridge/curator';

// ── Channels ────────────────────────────────────────────
export type { ChannelInfo, ChannelUpdate, ChannelConfig, ChannelConfigResponse } from './bridge/channels';
export { listChannels, updateChannel, getChannelConfig, updateChannelConfig } from './bridge/channels';

// ── Logs ────────────────────────────────────────────────
export type { LogLevel, LogFileInfo, LogFileList, LogReadResult, LogStreamData, LogStreamFrame } from './bridge/logs';
export { listLogFiles, readLogFile, openLogStream } from './bridge/logs';

// ── Health ──────────────────────────────────────────────
export { checkHealth } from './bridge/health';
