import Dexie, { type IndexableType, type Table } from 'dexie';
import type { MessageItem } from '@/pages/home/type';
import type { AgentConfig } from '../bridge/agent-config';
import type { SessionModelProfile } from '../bridge/session';
import { DEFAULT_CHARACTER } from '../defaultCharacter';

/** The preset's agent block (Agent models / Skills) — re-exported for consumers. */
export type { AgentConfig };

/** Lower bound of the compound index (smallest encoded value sharing the same session_id prefix) */
export const MIN_KEY = Dexie.minKey as IndexableType;

/** Upper bound of the compound index (largest encoded value sharing the same session_id prefix) */
export const MAX_KEY = Dexie.maxKey as IndexableType;

/**
 * Cached conversation history message records.
 *
 * Fields stay consistent with the backend's `messages` table in
 * `context_engine/store/db.py`, so rows returned by `/get_history_by_turn_page`
 * can be cached as-is (deduplication key: `id`).
 */
export interface CachedMessage {
  /** Auto-increment primary key from the database (deduplication basis) */
  id: number;
  /** Turn number */
  turn_num: number;
  /** Session ID */
  session_id: string;
  role: string;
  content: string | null;
  timestamp: string | null;
  /** Image array (matches the backend message rows; the history API has already parsed JSON into arrays).
   *  User messages store base64 (no data: prefix), AI messages store absolute file paths after persistence. */
  images: string[] | null;
  audios: string[] | null;
  videos: string[] | null;
  tool_call_id: string | null;
  tool_calls: string | null;
  tool_status: string | null;
  tool_name: string | null;
  /** Tool execution duration in ms (NULL on rows written before the column) */
  tool_duration_ms?: number | null;
  finish_reason: string | null;
  reasoning: string | null;
  reasoning_content: string | null;
  /** Model name (from the backend history row's model_name) */
  model_name: string | null;
  /** Input token count (from the backend history row's input_tokens) */
  input_tokens: number | null;
  /** Output token count (from the backend history row's output_tokens) */
  output_tokens: number | null;
  /**
   * Origin marker of the message row (backend `messages.origin` column, TEXT NULL).
   * `null`/`undefined` (missing key on legacy cached rows) = a real user message;
   * `"subagent_completion"` = a background-task completion carrier injected by the subagent
   * announce pipeline (rendered as a centered muted system card, not a user bubble).
   * Non-indexed field: no Dexie version bump or index needed (Dexie is schemaless beyond
   * the declared indexes), so rows carrying it cache as-is via bulkPut.
   */
  origin?: string | null;
}

/**
 * Cached character display info (avatar + name), keyed by `session_id`.
 *
 * Each session snapshots the "global pending profile" once when first opened and locks it to
 * that session's row. Therefore updating the avatar/name in system config afterwards only
 * affects new sessions (which snapshot the latest global profile again); old sessions keep
 * the snapshot taken when they were opened.
 *
 * An avatar can be a base64 data URL (`data:image/...;base64,...`, user-uploaded) or a
 * `/avatar/xxx.jpg` relative URL (built-in default, from `defaultCharacter.ts`);
 * the frontend `<img>` renders both directly, with no need to prepend the `static/` path.
 */
export interface CachedCharacter {
  /** Session ID; the global pending profile uses {@link GLOBAL_SESSION_KEY} as its primary key */
  session_id: string;
  userName: string;
  /** base64 data URL or `/avatar/xxx.jpg` relative URL */
  userAvatar: string;
  aiName: string;
  /** base64 data URL or `/avatar/xxx.jpg` relative URL */
  aiAvatar: string;
}

/**
 * Cached session-list entry (locally persisted placeholder for an empty session).
 *
 * The backend session list is derived from the message table, so when an empty session is
 * created (no messages sent yet) no corresponding record exists server-side. To cover the
 * offline scenario "a newly created conversation survives a refresh", the frontend persists
 * these placeholder entries in IndexedDB. They mirror the in-memory `historyList` state and
 * can be restored after refresh / restart.
 */
export interface CachedSessionMeta {
  /** Session ID */
  id: string;
  /** Session title (placeholder title for newly created unnamed sessions) */
  title: string;
  /** Creation time (local time string, shown in the left-hand list) */
  createTime: string;
  /** Local sort timestamp (used for newest-first merge sorting) */
  updatedAt: number;
  /** Bound project directory, mirrored for group ordering before the first server message. */
  projectDir?: string;
}

/**
 * Session custom-title override layer: separate from the sessions placeholder table so it
 * survives session promotion.
 *
 * The server-side session title is derived at read time from "the last user message"
 * (no server-side title storage). After the user renames a session inline in the left-hand
 * list, the custom title is written here and overrides the derived title when loading the list.
 */
export interface SessionTitleOverride {
  /** Session ID */
  id: string;
  /** User-defined custom title */
  title: string;
  /** Timestamp of the last rename (Date.now()) */
  updatedAt: number;
}

/**
 * User-uploaded chat-area background image (shown in both light/dark themes).
 *
 * A single global row (primary key {@link GLOBAL_SESSION_KEY}) stores one base64 data URL
 * plus the themed overlay opacity; it is not per-session. Read/written from the system
 * config "background settings".
 */
export interface CachedBackground {
  /** Global unique primary key, fixed to {@link GLOBAL_SESSION_KEY} */
  session_id: string;
  /** Background image base64 data URL (`data:image/...;base64,...`); empty string means not set yet */
  backgroundUrl: string;
  /** Overlay opacity (integer 0-100). White overlay in the light theme, black overlay in the dark theme;
   *  the higher the value, the closer the photo gets to pure white/pure black until fully washed out. Default 0 means no overlay. */
  backgroundOpacity: number;
}

/**
 * Draft cache record for a whole in-flight agent turn.
 *
 * The backend `aafter_agent` only triggers persistence once per turn, and only when the
 * entire LangGraph node returns successfully. Tool-calling phases, as well as turns that
 * error out or get aborted midway, are **never persisted server-side**. To avoid "losing
 * the stage content already produced earlier when the agent replies 'greeting → analysis →
 * tool call → tool result observation → final result' because some step errors out or the
 * final result is never emitted", the frontend caches the entire in-flight `MessageItem[]`
 * into the local IndexedDB `drafts` table.
 *
 * The key is `[session_id + turn_num]`: `turn_num` uses the same **positive turn number**
 * as live messages (see {@link DraftTurn.turn_num}). The server's `aafter_agent` only
 * persists a turn after the whole LangGraph node returns successfully; in-flight / error /
 * aborted turns produce no server row at all, so a draft's `turn_num` never collides with
 * any persisted row. Drafts live in the separate `drafts` table and do not pollute
 * `cachedMaxTurnNum` (that function only queries the `messages` table).
 *
 * Each step (send / tool_start / tool_end / tool_result / error / first text chunk /
 * server onDone) rewrites this row wholesale, achieving "cache per step"; text appends are
 * merged with a ~200ms debounce. The row is cleared after the server persists successfully
 * (reconciled via onDone / `loadSessionHistory`).
 */
export interface DraftTurn {
  /** Session ID */
  session_id: string;
  /**
   * This turn's number, consistent with the incrementing positive `turn_num` within the same
   * session in the server's `messages` table. Each `MessageItem` inside the draft row's
   * `messages` uses a local negative temporary id (`tempIdCounter` incrementing from
   * -1000000, so ascending id order within a turn equals creation order); during
   * reconciliation, draft rows with negative ids can be replaced by the server's positive-id
   * rows to complete deduplication.
   */
  turn_num: number;
  /** All messages of the in-flight turn (local negative temporary ids; ascending id order equals creation order) */
  messages: MessageItem[];
}

/**
 * Cached subagent run records.
 *
 * Pushed in real time by the backend `/subagents/ws` WebSocket (events `subagent_spawned` /
 * `subagent_ended`), and backfilled (gap filling) via `GET /subagents/runs` after first
 * load / session switch / WS reconnection. Fields stay consistent with the backend's
 * `_PUBLIC_FIELDS` in `server/trigger/http/subagent.py`.
 *
 * Primary key is `run_id`; `requester_session_key` is used to highlight, in the frontend
 * "background tasks" view, the subagents spawned by the current session.
 */
export interface CachedSubagentRun {
  run_id: string;
  child_session_key: string | null;
  requester_session_key: string | null;
  task: string | null;
  task_name: string | null;
  label: string | null;
  agent_id: string | null;
  depth: number | null;
  role: string | null;
  control_scope: string | null;
  generation: number | null;
  ended_reason: string | null;
  pause_reason: string | null;
  execution: {
    status?: string | null;
    outcome?: string | null;
    started_at?: string | null;
    completed_at?: string | null;
  } | null;
  completion: {
    required?: boolean | null;
    owner_session_key?: string | null;
    result_text?: string | null;
    captured_at?: string | null;
  } | null;
  delivery: { status?: string | null; attempt_count?: number | null; delivered_at?: string | null } | null;
}

/**
 * Locally persisted AI persona preset: a named snapshot of the editable workspace
 * persona files, saved/restored from the "persona dialog".
 *
 * `content` maps each persona file basename to its full text; keys are exactly
 * 'SOUL.md' / 'USER.md' (the same basenames used by the
 * persona dialog tabs and the backend `/system_prompt` API). Uniqueness of `name` is
 * validated at the application layer (trim + case-insensitive), not by the database
 * (Dexie has no unique indexes).
 *
 * ROLE.md is deliberately NOT part of `content`: its role statement is recomposed
 * from {@link PersonaPreset.character} in the active UI language on apply.
 */
export interface PersonaPreset {
  /** Auto-increment primary key assigned by Dexie on insert */
  id?: number;
  /** Display name (stored trimmed, original case kept; duplicate check is case-insensitive) */
  name: string;
  /** Persona file contents keyed by exact basenames: 'SOUL.md' | 'USER.md' */
  content: Record<string, string>;
  /**
   * Character display info captured with the preset (both role names + avatars) —
   * the Character Setup part of the preset. Optional: presets saved before the role tab
   * moved into the persona panel carry none, and applying one leaves the current
   * character untouched.
   */
  character?: PresetCharacter;
  /**
   * Agent config captured with the preset (its Agent models / Skills tabs): the
   * per-role model profiles and the skill index selection. Optional — presets
   * saved before those tabs existed carry none, and applying one writes "every
   * default" (role tiers, every skill). It rides along without a Dexie version
   * bump: it is not an indexed field.
   */
  agent?: AgentConfig;
  /**
   * The MAIN agent's model choice (the Agent models tab's Main agent sub-tab): a profile
   * descriptor, or null for "follow the environment config". Optional — a preset
   * saved before the sub-tab existed leaves the session's model untouched.
   * Non-indexed, so it rides along without a Dexie version bump.
   */
  main_model?: SessionModelProfile | null;
  /** Creation time (epoch ms) */
  createdAt: number;
  /** Last content-update time (epoch ms) */
  updatedAt: number;
}

/** Character display snapshot a persona preset carries (the roles: who plays whom). */
export interface PresetCharacter {
  userName: string;
  userAvatar: string;
  aiName: string;
  aiAvatar: string;
}

/**
 * Per-session persona preset binding: which preset the session was created with.
 *
 * Purely local bookkeeping — the persona itself is frozen into the session's
 * prompt snapshot at its first build, so this row only powers the display (the
 * top-bar preset button). A session created before the binding existed has no
 * row and reads as "Nothing selected" (nothing selected).
 */
export interface SessionPresetBinding {
  /** Session id (primary key) */
  session_id: string;
  /** Preset id at binding time: the built-in 'pure' or `user:<dexie id>` */
  preset_id: string;
  /** Preset display name at binding time (fallback when a user preset was deleted) */
  preset_name: string;
}

/**
 * One recorded browser visit (the toolbox browser panel's history).
 *
 * Written on every navigation of the panel (both iframe and CDP mode), lived in
 * IndexedDB so the history survives a reload and an app restart. A repeated
 * visit to the same URL within a short window UPDATEs the newest row instead of
 * appending (CDP reports several `page` frames per navigation).
 */
export interface BrowserVisit {
  /** Auto-increment primary key. */
  id?: number;
  /** Which session visited the page. */
  sessionId: string;
  /** The visited URL (normalized: a bare host gets https://). */
  url: string;
  /** The page title when known (CDP mode reports it; an iframe cannot read it cross-origin). */
  title: string;
  /** Visit time (epoch ms). */
  visitedAt: number;
}

/**
 * One executed palette command (the Ctrl+K panel's search history).
 *
 * A snapshot of what the user ran — the label and icon are copied so a deleted
 * skill or a renamed command still reads correctly in the history.
 */
export interface CommandHistoryEntry {
  /** Auto-increment primary key. */
  id?: number;
  /** The command's registry id (`toolbar.skills`, `skill.<name>`…). */
  commandId: string;
  /** Label at execution time. */
  label: string;
  /** Icon class at execution time. */
  icon?: string;
  /** Execution time (epoch ms); the history orders by this. */
  executedAt: number;
}

/** Primary key of the global pending profile in the character table (not a real session ID) */
export const GLOBAL_SESSION_KEY = '__global__';

/**
 * Built-in default character info (so callers can map it into a `CachedCharacter` snapshot).
 *
 * The default avatar/names are built into the frontend (see `defaultCharacter.ts`);
 * used as the fallback when the global profile row does not exist yet, or a session has
 * no snapshot yet.
 */
export const DEFAULT_CACHED_CHARACTER: Pick<CachedCharacter, 'userName' | 'userAvatar' | 'aiName' | 'aiAvatar'> = {
  userName: DEFAULT_CHARACTER.userName,
  userAvatar: DEFAULT_CHARACTER.userAvatar,
  aiName: DEFAULT_CHARACTER.aiName,
  aiAvatar: DEFAULT_CHARACTER.aiAvatar
};

class HistoryDb extends Dexie {
  /** Session message cache. */
  messages!: Table<CachedMessage, number>;
  /** Per-session character display info table (primary key session_id, including the global {@link GLOBAL_SESSION_KEY} row) */
  character!: Table<CachedCharacter, string>;
  /** Locally persisted session-list placeholder table (restores empty sessions created before a refresh that have no messages yet) */
  sessions!: Table<CachedSessionMeta, string>;
  /** Draft cache table for in-flight agent turns (primary key [session_id+turn_num], see {@link DraftTurn}) */
  drafts!: Table<DraftTurn, [string, number]>;
  /** User-uploaded chat-area background image table (primary key session_id, fixed to the global row {@link GLOBAL_SESSION_KEY}) */
  background!: Table<CachedBackground, string>;
  /** Cached subagent run records table (primary key run_id, see {@link CachedSubagentRun}) */
  subagentRuns!: Table<CachedSubagentRun, string>;
  /** Session custom-title override table (primary key session id, see {@link SessionTitleOverride}) */
  sessionTitles!: Table<SessionTitleOverride, string>;
  /** AI persona preset table (auto-increment primary key id; name uniqueness is validated at the application layer, see {@link PersonaPreset}) */
  personaPresets!: Table<PersonaPreset, number>;
  /** Per-session persona preset binding (primary key session_id, see {@link SessionPresetBinding}) */
  sessionPresets!: Table<SessionPresetBinding, string>;
  /** Browser visit history (auto-increment id, see {@link BrowserVisit}) */
  browserVisits!: Table<BrowserVisit, number>;
  /** Executed palette commands (auto-increment id, see {@link CommandHistoryEntry}) */
  commandHistory!: Table<CommandHistoryEntry, number>;
  /** User shortcut overrides, keyed by shortcut id (see {@link ShortcutRow}) */
  shortcuts!: Table<ShortcutRow, string>;
  /** App-level flags, keyed by name (see {@link AppFlag}) */
  appFlags!: Table<AppFlag, string>;
  /** Recently uploaded media, keyed by content hash (see {@link UploadCacheRow}) */
  uploadCache!: Table<UploadCacheRow, number>;

  constructor() {
    super(cacheDbName());
    // version(1) is the fresh-start schema (no legacy user data to preserve);
    // later versions are additive table bumps, with no upgrade hooks.
    this.version(1).stores({
      // Primary key id; compound index [session_id+turn_num] for per-session queries and deduplication.
      // Single-column session_id is used to clear a session's cache.
      messages: 'id, [session_id+turn_num], session_id',
      // Caches each session's avatar/name snapshot keyed by session_id (including the global row).
      character: 'session_id',
      // Local session-list placeholders (primary key is the session id).
      sessions: 'id, updatedAt',
      // Compound primary key [session_id+turn_num]: whole-turn drafts are read/written by session + turn.
      drafts: '[session_id+turn_num], session_id',
      // Global background image (primary key session_id=GLOBAL_SESSION_KEY).
      background: 'session_id',
      // Subagent run records cache (primary key run_id).
      subagentRuns: 'run_id',
      // Session custom-title overrides (primary key is the session id); survives session promotion.
      sessionTitles: 'id',
      // AI persona presets (auto-increment primary key id; indexes support listing by creation
      // time and by name).
      personaPresets: '++id, name, createdAt, updatedAt'
    });
    // version(2): the per-session persona preset binding. Dexie merges schemas
    // across versions, so the version(1) tables above stay as declared; this
    // bump only adds the new table (an existing database gets it created on the
    // first open after the upgrade).
    this.version(2).stores({
      sessionPresets: 'session_id'
    });
    // version(3): the browser panel's visit history. Same additive bump: the
    // table is created on the first open after the upgrade, older rows are
    // untouched.
    this.version(3).stores({
      browserVisits: '++id, url, visitedAt, sessionId'
    });
    // version(4): the command palette's search history. Same additive bump — only
    // the new table is declared; every earlier table keeps its v1-v3 shape.
    this.version(4).stores({
      commandHistory: '++id, commandId, executedAt'
    });
    // version(5): user shortcut overrides. Same additive bump.
    this.version(5).stores({
      shortcuts: 'id'
    });
    // version(6): app-level flags (onboarding seen bit …). Additive bump.
    this.version(6).stores({
      appFlags: 'key'
    });
    // version(7): recent uploads, keyed by content hash for the short-TTL
    // dedupe cache. Additive bump — rows are disposable by design.
    this.version(7).stores({
      uploadCache: '++id, sha256, url, session_id, created_at, upload_id, file_name, total_chunks, status'
    });
  }
}

/**
 * One recently uploaded media row, keyed by the payload's SHA-256.
 *
 * The cache is a short-TTL dedupe (30 s): sending the same bytes twice in one
 * compose window reuses the URL instead of re-uploading. `session_id` is
 * provenance only — the served URL is shared by the per-kind static mount.
 */
export interface UploadCacheRow {
  id?: number;
  sha256: string;
  url: string;
  session_id: string;
  created_at: number;
  /** Server-side upload session, present while a chunked upload runs. */
  upload_id?: string;
  file_name?: string;
  total_chunks?: number;
  status?: 'uploading' | 'completed' | 'failed';
}

/**
 * One app-level flag (the onboarding "seen" bit and anything else that must
 * survive a reload). Small scalars only — this is a key/value switchboard, not
 * a cache.
 */
export interface AppFlag {
  key: string;
  value: unknown;
}

/**
 * One shortcut override.
 *
 * The id is the `SHORTCUT_BINDINGS` id ('send-message', 'command-palette' …) and
 * `keys` is the JSON form of its `KeyCombo`. Removing a row restores the
 * built-in default, so the table only ever holds what the user changed.
 */
export interface ShortcutRow {
  id: string;
  keys: string;
}

/**
 * Resolve the Dexie database name for the active cell.
 *
 * Fleet hosts every cell on one origin, so IndexedDB is otherwise shared by all
 * cells and empty-session placeholders, drafts and title overrides leak across
 * them (a session created in `admin` showed up in `team-a` before its first
 * message was persisted). The Ingress sets `sherry_tenant` before the SPA loads,
 * and switching cells reloads the page, so scoping the database name to that
 * cookie gives every cell its own local cache. A standalone cell has no such
 * cookie and keeps the historical database name.
 */
export function cacheDbName(): string {
  const fallback = 'ema-history-cache';
  if (typeof document === 'undefined') return fallback;
  const match = document.cookie.match(/(?:^|;\s*)sherry_tenant=([^;]+)/);
  if (!match) return fallback;
  try {
    const tenant = decodeURIComponent(match[1] ?? '').trim();
    return tenant ? `${fallback}--${tenant}` : fallback;
  } catch {
    return fallback;
  }
}

/**
 * Global unique Dexie database instance (used to cache conversation history).
 */
export const db = new HistoryDb();
