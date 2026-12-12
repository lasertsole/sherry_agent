/**
 * Session-scoped bridge calls: history, session clear and subagent run
 * management (background tasks).
 *
 * Session history/clear still use registered Tauri IPC commands with a REST
 * fallback. Subagent run management always hits the Python REST API directly —
 * there are no matching native commands registered in src-tauri.
 *
 * @module bridge/session
 */
import type { HistoryMessage } from '~/types/backend/HistoryMessage';
// Explicit import (instead of the Nuxt auto-import) so the 409 branch can be
// mocked in unit tests; it is the same module the rest of the bridge imports.
import { fetchApiRaw } from '../requestApi';
import { invokeNative } from './transport';

/**
 * A single sub-agent run record surfaced to the "background tasks" tab.
 *
 * Mirrors the serialized `SubagentRunRecord` returned by `GET /subagents/runs`
 * on the backend. Only the public/safe subset of fields is exposed.
 */
export interface SubagentRun {
  run_id: string;
  task_run_id?: string | null;
  child_session_key: string;
  requester_session_key: string;
  task: string;
  task_name?: string | null;
  label?: string | null;
  agent_id?: string;
  depth?: number;
  role?: string;
  control_scope?: string;
  generation?: number;
  swarm_group_id?: string | null;
  swarm_run_state?: string | null;
  ended_reason?: string | null;
  pause_reason?: string | null;
  execution: {
    status: string;
    started_at: number | null;
    ended_at: number | null;
    outcome: { status: string; error: string | null } | null;
    transcript_target?: string | null;
  };
  completion: {
    required: boolean;
    result_text: string | null;
    captured_at: number | null;
  };
  delivery: {
    status: string;
    payload?: string | null;
    attempt_count?: number;
    last_error?: string | null;
    last_attempt_at?: number | null;
    suspended_at?: number | null;
    discard_reason?: string | null;
    delivered_at?: number | null;
  };
}

/** Expert draft extracted from an existing session's persisted settings. */
export interface ExpertSnapshot {
  name: string;
  description: string;
  persona_prompt: string;
  model: string;
  thinking: string;
  functional_role: string;
  skills: string[];
}

/**
 * Read the expert draft for a session (no mutation).
 * @param sessionId
 * @param title
 */
export async function getExpertSnapshot(sessionId: string, title?: string): Promise<{ expert: ExpertSnapshot }> {
  const query = title ? `?title=${encodeURIComponent(title)}` : '';
  return fetchApiPayload<{ expert: ExpertSnapshot }>({
    url: `/sessions/${encodeURIComponent(sessionId)}/expert-snapshot${query}`,
    method: 'get'
  });
}

/**
 * Create a session bound to a one-time snapshot of an expert's config.
 * @param expertName
 * @param sessionId
 * @param title
 */
export async function createSessionFromExpert(
  expertName: string,
  sessionId?: string,
  title?: string
): Promise<{ session_id: string; expert_id: string; title: string }> {
  return fetchApiPayload<{ session_id: string; expert_id: string; title: string }>({
    url: '/sessions/from-expert',
    opts: {
      expert_name: expertName,
      ...(sessionId ? { session_id: sessionId } : {}),
      ...(title ? { title } : {})
    },
    method: 'post'
  });
}

/**
 * Clear all state for a session.
 * @param sessionId
 */
export async function clearSession(sessionId: string): Promise<void> {
  const native = await invokeNative('session_clear', { request: { session_id: sessionId } });
  if (native === null) {
    await fetchApi({
      url: '/sessions',
      opts: { session_id: sessionId },
      method: 'delete'
    });
  }
}

/** Server-created side chat (child of one main session). */
export interface CreatedSideChat {
  sessionId: string;
  parentSessionId: string;
  /** The parent turn the child was branched from (null = a side chat). */
  forkTurnNum: number | null;
  /** Whether the child carries a parent transcript snapshot. */
  inherited: boolean;
  /** True when the idempotency key matched an earlier creation (same child). */
  deduplicated: boolean;
}

/** Creation options shared by side chats and branches. */
export interface CreateSideChatOptions {
  /**
   * Idempotency key: the same (parent, key) pair answers the SAME child instead
   * of building a second complete fork. Omitted = the legacy every-call-forks path.
   */
  clientRequestId?: string;
  /**
   * BRANCH fork point: a 1-based parent turn. Omitted = a side chat, which
   * inherits the parent's last completed answer.
   */
  forkTurnNum?: number;
}

/**
 * Create a side-chat session (or a branch) and its parent link.
 *
 * The server forks the parent's checkpoint transcript for model-only
 * inheritance; the UI history still starts empty.
 * @param parentSessionId The main session the selection/fork came from.
 * @param options Idempotency key and the optional branch fork turn.
 */
export async function createSideChat(
  parentSessionId: string,
  options: CreateSideChatOptions = {}
): Promise<CreatedSideChat> {
  const res = await fetchApiPayload<{
    success?: boolean;
    session_id?: string;
    parent_session_id?: string;
    fork_turn_num?: number | null;
    inherited?: boolean;
    deduplicated?: boolean;
  }>({
    url: '/sessions/side_chat',
    method: 'post',
    opts: {
      parent_session_id: parentSessionId,
      client_request_id: options.clientRequestId,
      ...(options.forkTurnNum != null ? { fork_turn_num: options.forkTurnNum } : {})
    }
  });
  if (!res.session_id) throw new Error('side chat creation returned no session_id');
  return {
    sessionId: res.session_id,
    parentSessionId: res.parent_session_id ?? parentSessionId,
    forkTurnNum: typeof res.fork_turn_num === 'number' ? res.fork_turn_num : null,
    inherited: res.inherited === true,
    deduplicated: res.deduplicated === true
  };
}

/** One (child → parent) branch link, as the session list needs it. */
export interface SessionBranchLink {
  childSessionId: string;
  parentSessionId: string;
  /** The parent turn the child was branched from (null = a side chat). */
  forkTurnNum: number | null;
}

/**
 * Every branch/side-chat link (one small table read; the sidebar marks rows).
 * @returns The links, newest-agnostic; empty when the server is unreachable.
 */
export async function listSideChatLinks(): Promise<SessionBranchLink[]> {
  const res = await fetchApiPayload<{
    links?: Array<{ child_session_id?: string; parent_session_id?: string; fork_turn_num?: number | null }>;
  }>({ url: '/sessions/side_chat/links', method: 'get' });
  return (res.links ?? [])
    .filter(link => !!link.child_session_id && !!link.parent_session_id)
    .map(link => ({
      childSessionId: String(link.child_session_id),
      parentSessionId: String(link.parent_session_id),
      forkTurnNum: typeof link.fork_turn_num === 'number' ? link.fork_turn_num : null
    }));
}

/**
 * The branch link of ONE session ("am I a side chat / branch, and from where?").
 * @param sessionId Session to inspect.
 * @returns The parent link, or null for a root session.
 */
export async function fetchSessionLink(sessionId: string): Promise<SessionBranchLink | null> {
  const res = await fetchApiPayload<{
    parent_session_id?: string;
    fork_turn_num?: number | null;
  }>({
    url: `/sessions/side_chat/link?session_id=${encodeURIComponent(sessionId)}`,
    method: 'get'
  });
  if (!res.parent_session_id) return null;
  return {
    childSessionId: sessionId,
    parentSessionId: String(res.parent_session_id),
    forkTurnNum: typeof res.fork_turn_num === 'number' ? res.fork_turn_num : null
  };
}

/**
 * List the side-chat children of one parent (used to clear their local caches
 * when the parent is deleted).
 * @param parentSessionId Parent session id.
 * @returns Child session ids (empty on an unreachable server).
 */
export async function listSideChatChildren(parentSessionId: string): Promise<string[]> {
  const res = await fetchApiPayload<{ children?: string[] }>({
    url: `/sessions/side_chat?parent_session_id=${encodeURIComponent(parentSessionId)}`,
    method: 'get'
  });
  return Array.isArray(res.children) ? res.children : [];
}

/**
 * Explicitly purge one side chat on the server. Closing the right-sidebar tab
 * does NOT call this; it exists for an explicit discard and is kept separate
 * from the parent-deletion cascade (which the server runs itself).
 * @param sessionId Child session id.
 * @param parentSessionId Parent session id (guards against deleting a normal session).
 */
export async function deleteSideChat(sessionId: string, parentSessionId?: string): Promise<void> {
  await fetchApi({
    url: '/sessions/side_chat',
    method: 'delete',
    opts: {
      session_id: sessionId,
      ...(parentSessionId ? { parent_session_id: parentSessionId } : {})
    }
  });
}

/**
 * Fetch the list of sub-agent runs spawned under a session (background tasks).
 *
 * Uses the Python `GET /subagents/runs` endpoint directly in both browser and
 * Tauri webview mode (no native command is registered for this route).
 *
 * @param sessionId Session whose descendant sub-agent runs should be returned.
 * @param scope "descendants" (default) returns the full spawned tree;
 *              "controller" returns runs where the session is requester or child.
 */
export async function fetchSubagentRuns(
  sessionId: string,
  scope: 'descendants' | 'controller' = 'descendants'
): Promise<SubagentRun[]> {
  const res = await fetchApiPayload<{ runs?: SubagentRun[] }>({
    url: '/subagents/runs',
    opts: { session_id: sessionId, scope },
    method: 'get'
  });
  const resp = res.runs ?? [];
  return Array.isArray(resp) ? resp : [];
}

/**
 * Fetch a single sub-agent run plus its entire descendant subtree (background tasks).
 *
 * Used to perform a scoped refresh of only the currently focused task tree box,
 * instead of re-fetching the whole session.
 *
 * Uses the Python `GET /subagents/runs?run_id=...` endpoint directly in both
 * browser and Tauri webview mode.
 *
 * @param runId The root run whose subtree (including itself) should be returned.
 */
export async function fetchSubagentRunSubtree(runId: string): Promise<SubagentRun[]> {
  const res = await fetchApiPayload<{ runs?: SubagentRun[] }>({
    url: '/subagents/runs',
    opts: { run_id: runId },
    method: 'get'
  });
  const resp = res.runs ?? [];
  return Array.isArray(resp) ? resp : [];
}

/**
 * Delete a sub-agent run and its entire descendant subtree (background tasks).
 *
 * Permanently removes the root run plus all of its descendants from the
 * backend registry (in-memory + SQLite) and clears its attachments dir.
 *
 * Uses the Python `DELETE /subagents/runs` endpoint directly in both browser
 * and Tauri webview mode.
 *
 * @param runId The root run id whose subtree should be removed.
 * @returns The number of runs removed from the backend.
 */
export async function deleteSubagentRunSubtree(runId: string): Promise<number> {
  const res = await fetchApi<{ success?: boolean; removed?: number }>({
    url: '/subagents/runs',
    opts: { run_id: runId },
    method: 'delete'
  });
  const resp = res ?? {};
  return typeof resp.removed === 'number' ? resp.removed : 0;
}

/**
 * Steer (redirect / resume) a running sub-agent run (background tasks).
 *
 * Cancels the run's current execution and re-dispatches the child agent on the
 * SAME checkpointer thread with the new direction injected (generation +1), so
 * the child continues from its persisted conversation state. Works for
 * RUNNING/INTERRUPTED runs; an empty payload simply resumes an interrupted
 * run. Also revives a run orphaned by a backend restart (zombie RUNNING).
 *
 * Browser/Tauri webview mode hits the Python `POST /subagents/steer` endpoint
 * directly (backend sends `Access-Control-Allow-Origin: *`, so no dedicated
 * Tauri IPC command is required).
 *
 * @param runId The run to steer.
 * @param payload New task and/or additional instructions; both optional.
 * @param payload.new_task New task direction injected into the child agent.
 * @param payload.new_instructions Additional steering instructions appended to the thread.
 * @returns The updated run record, or null when the backend rejected the steer
 *          (terminal/collector state, rate-limited, control denied) or the
 *          request failed.
 */
export async function steerSubagentRun(
  runId: string,
  payload: { new_task?: string; new_instructions?: string } = {}
): Promise<SubagentRun | null> {
  const res = await fetchApi<{ run?: SubagentRun }>({
    url: '/subagents/steer',
    opts: { run_id: runId, ...payload },
    method: 'post'
  });
  const resp = res ?? {};
  return resp.run ?? null;
}

/**
 * Retrieve conversation history.
 * @param sessionId
 * @param lastTurnCount
 */
export async function getHistory(sessionId: string, lastTurnCount: number = 10): Promise<HistoryMessage[]> {
  const native = await invokeNative<HistoryMessage[]>('session_history', {
    request: { session_id: sessionId, last_turn_count: lastTurnCount }
  });
  if (native !== null) return native.value;
  return fetchApiPayload<HistoryMessage[]>({
    url: '/n_turns_history_messages',
    opts: { session_id: sessionId, last_turn_count: lastTurnCount },
    method: 'get'
  });
}

/**
 * Thinking control payload shapes. `mode: "on_off"` models use the boolean
 * switch; `mode: "levels"` models are always-think gateways whose control is
 * a low/high/max selector (`level: "low" | "high" | "max"`).
 */
export type ThinkingMode = 'on_off' | 'levels';
/** The seven thinking levels, least to most (mirrors the backend enum). */
export type ThinkingLevel = 'off' | 'minimal' | 'low' | 'medium' | 'high' | 'xhigh' | 'max';
export type ThinkingValue = boolean | ThinkingLevel;

/** Toolbar shield control: how much the session may do unattended. */
export type AccessMode = 'plan' | 'confirm_all' | 'auto_edit' | 'full_access';

/** Modes the backend understands, for narrowing a raw payload value. */
const ACCESS_MODES: AccessMode[] = ['plan', 'confirm_all', 'auto_edit', 'full_access'];

/**
 * Narrow a raw ``mode`` payload value to an :type:`AccessMode`.
 * @param raw
 */
const toAccessMode = (raw: string | undefined): AccessMode => ACCESS_MODES.find(mode => mode === raw) ?? 'auto_edit';

/**
 * Read the session's access mode (``auto_edit`` unless another one was chosen).
 * @param sessionId
 */
export async function fetchAccessMode(sessionId: string): Promise<AccessMode> {
  const res = await fetchApiPayload<{ mode?: string }>({
    url: '/sessions/access_mode',
    opts: { session_id: sessionId },
    method: 'get'
  });
  return toAccessMode(res.mode);
}

/**
 * Switch the session's access mode; applies from the next tool call on.
 * ``confirm_all`` and ``full_access`` are mutually exclusive — the backend
 * clears the other flag on every write, and ``auto_edit`` clears both.
 * @param sessionId
 * @param mode
 */
export async function setAccessMode(sessionId: string, mode: AccessMode): Promise<AccessMode> {
  const res = await fetchApiPayload<{ mode?: string }>({
    url: '/sessions/access_mode',
    opts: { session_id: sessionId, mode },
    method: 'put'
  });
  return toAccessMode(res.mode);
}

/** Web-search backends the Web Search panel can pick between. */
export type SearchBackend = 'tavily' | 'searxng';

/** The SearXNG side of a backend state: its connection and how it is built. */
export interface SearxngStatus {
  /** `SEARXNG_URL` is set — the instance can be reached at all. */
  configured: boolean;
  /** Instance base URL (empty when unconfigured). */
  url: string;
  engines: string;
  categories: string;
  proxy: string;
  verify_tls: boolean;
}

/**
 * The `.env` file as the Web Search panel edits it.
 *
 * Those keys are WITHHELD from `GET /env` (this panel owns them: there is one
 * editing surface per setting), so the state payload carries their file values.
 * They are what a save writes and what the next boot reads — while `searxng` /
 * `tavily_available` report what THIS process loaded, which is what lets the
 * panel say "saved, restart to apply".
 */
export interface SearchEnvView {
  searxng_url: string;
  searxng_proxy: string;
  searxng_engines: string;
  searxng_categories: string;
  searxng_verify_tls: boolean;
  /** A Tavily key sits in the file (only the flag travels; never the value). */
  tavily_key_present: boolean;
}

/**
 * Per-session web-search backend state (`GET /sessions/search_backend`).
 *
 * `backend` is the session's explicit choice (`null` = follow the environment
 * default), while `effective` is what the tool will actually use — resolved
 * with the same availability-aware rule the tool applies, so the panel can show
 * "Tavily downgrades to SearXNG" without guessing.
 */
export interface SearchBackendState {
  backend: SearchBackend | null;
  effective: SearchBackend;
  /** The choice was parked mid-turn and lands on the next turn. */
  pending: boolean;
  /** The value the parked choice will apply (`null` = follow the default). */
  pending_value: SearchBackend | null;
  /** `TAVILY_API_KEY` is live in this process (configured AND loaded at boot). */
  tavily_available: boolean;
  searxng: SearxngStatus;
  /** The `.env` file view the panel edits. */
  env: SearchEnvView;
}

/**
 * Narrow a raw backend payload value to a :type:`SearchBackend` or null.
 * @param raw
 */
const toSearchBackend = (raw: unknown): SearchBackend | null => (raw === 'tavily' || raw === 'searxng' ? raw : null);

/**
 * Read the session's web-search backend state (choice + availability).
 * @param sessionId
 */
export async function fetchSearchBackend(sessionId: string): Promise<SearchBackendState> {
  const res = await fetchApiPayload<
    Partial<SearchBackendState> & {
      searxng?: Partial<SearxngStatus>;
      env?: Partial<SearchEnvView>;
    }
  >({
    url: '/sessions/search_backend',
    opts: { session_id: sessionId },
    method: 'get'
  });
  const env: Partial<SearchEnvView> = res.env ?? {};
  return {
    backend: toSearchBackend(res.backend),
    effective: toSearchBackend(res.effective) ?? 'tavily',
    pending: res.pending === true,
    pending_value: toSearchBackend(res.pending_value),
    tavily_available: res.tavily_available === true,
    searxng: {
      configured: res.searxng?.configured === true,
      url: String(res.searxng?.url ?? ''),
      engines: String(res.searxng?.engines ?? ''),
      categories: String(res.searxng?.categories ?? ''),
      proxy: String(res.searxng?.proxy ?? ''),
      verify_tls: res.searxng?.verify_tls !== false
    },
    env: {
      searxng_url: String(env.searxng_url ?? ''),
      searxng_proxy: String(env.searxng_proxy ?? ''),
      searxng_engines: String(env.searxng_engines ?? ''),
      searxng_categories: String(env.searxng_categories ?? ''),
      searxng_verify_tls: env.searxng_verify_tls !== false,
      tavily_key_present: env.tavily_key_present === true
    }
  };
}

/**
 * Choose the session's web-search backend (``null`` clears the override and
 * follows the environment default). A choice made mid-turn is parked by the
 * backend and lands on the next turn — `pending` says which it was.
 * @param sessionId
 * @param backend
 */
export async function setSearchBackend(
  sessionId: string,
  backend: SearchBackend | null
): Promise<{ backend: SearchBackend | null; pending: boolean }> {
  const res = await fetchApiPayload<{ backend?: unknown; pending?: unknown }>({
    url: '/sessions/search_backend',
    opts: { session_id: sessionId, backend },
    method: 'put'
  });
  return { backend: toSearchBackend(res.backend), pending: res.pending === true };
}

export interface ContextUsage {
  /** Context window of the configured main LLM. */
  window: number;
  /** Prompt size the provider reported for the session's last finished turn. */
  total: number;
  /** System-prompt estimate, skill index excluded. */
  system: number;
  /** Skill-index estimate (the ``<available_skills>`` block). */
  skills: number;
  /** Main tool-schema estimate. */
  tools: number;
  /** Rest of the reported prompt (the conversation itself). */
  messages: number;
  /** Session-wide cached-prompt share (cached / prompt tokens), null when unknown. */
  cache_hit_ratio: number | null;
  /** Configured main-model output cap, null when unset. */
  max_output: number | null;
  /** Absolute token line at which summarization compacts. */
  compress_tokens: number;
  /** compress_tokens / window (kept for clients that only know the ratio). */
  compress_ratio: number;
}

/**
 * Read the session's context accounting: the window, the reported prompt size
 * and how it splits into system prompt / tool schemas / messages.
 * @param sessionId
 */
export async function fetchContextUsage(sessionId: string): Promise<ContextUsage> {
  const res = await fetchApiPayload<ContextUsage>({
    url: '/context_usage',
    opts: { session_id: sessionId },
    method: 'get'
  });
  return {
    window: Number(res.window ?? 0),
    total: Number(res.total ?? 0),
    system: Number(res.system ?? 0),
    skills: Number(res.skills ?? 0),
    tools: Number(res.tools ?? 0),
    messages: Number(res.messages ?? 0),
    cache_hit_ratio: typeof res.cache_hit_ratio === 'number' ? res.cache_hit_ratio : null,
    max_output: typeof res.max_output === 'number' ? res.max_output : null,
    compress_tokens: Number(res.compress_tokens ?? 0),
    compress_ratio: Number(res.compress_ratio ?? 0)
  };
}

/** One tool definition the session's model can call. */
export interface ContextToolDefinition {
  name: string;
  description: string;
  /** JSON schema of the tool's arguments (absent for a schema-less tool). */
  parameters?: Record<string, unknown>;
}

/** One transcript row as the context viewer shows it. */
export interface ContextMessage {
  /** ``human`` / ``ai`` / ``tool`` / ``system``. */
  role: string;
  content: string;
  /** Why an injected row exists (``project_dir`` / ``git_head`` / ``task_intent``…). */
  origin?: string;
  /** The injected-carrier marker (see the workspace-notice contract). */
  internal?: boolean;
  tool_calls?: Array<{ name: string; args: string }>;
  tool_call_id?: string;
  /** The AI row's chain-of-thought (`additional_kwargs.reasoning_content`). */
  reasoning?: string;
  /** The row (or its reasoning) was clipped to the served bound. */
  truncated?: boolean;
}

/** The content behind the usage accounting: prompt, tools and live transcript. */
export interface ContextInspect {
  window: number;
  system_prompt: string;
  system_tokens: number;
  tools: ContextToolDefinition[];
  tool_tokens: number;
  messages: ContextMessage[];
  message_tokens: number;
  /** Rows clipped by the per-message bound. */
  truncated: number;
  /** Non-empty when the checkpoint read failed (the rest still renders). */
  state_error: string;
}

/**
 * Read the session's live context content — the system prompt the chain
 * injected, the tool definitions the model sees, and the message list the
 * checkpointer holds (what the next call would receive).
 * @param sessionId
 */
export async function fetchContextInspect(sessionId: string): Promise<ContextInspect> {
  const res = await fetchApiPayload<Record<string, unknown>>({
    url: '/context/inspect',
    opts: { session_id: sessionId },
    method: 'get'
  });
  return {
    window: Number(res.window ?? 0),
    system_prompt: String(res.system_prompt ?? ''),
    system_tokens: Number(res.system_tokens ?? 0),
    tools: Array.isArray(res.tools) ? (res.tools as ContextToolDefinition[]) : [],
    tool_tokens: Number(res.tool_tokens ?? 0),
    messages: Array.isArray(res.messages) ? (res.messages as ContextMessage[]) : [],
    message_tokens: Number(res.message_tokens ?? 0),
    truncated: Number(res.truncated ?? 0),
    state_error: String(res.state_error ?? '')
  };
}

export interface ThinkingState {
  mode: ThinkingMode;
  enabled: boolean | null;
  level: ThinkingLevel | null;
  /** What an UNSET on/off control follows (the MAIN_LLM_ENABLE_THINKING env flag). */
  defaultEnabled?: boolean;
  /** What an UNSET level control follows (mirrors reasoning_effort's default). */
  defaultLevel?: ThinkingLevel;
  /** Levels the session's model accepts, clamp order (backend-declared). */
  levels?: ThinkingLevel[];
  /** True when the choice was parked mid-turn and lands on the next turn. */
  pending?: boolean;
}

/** The raw wire payload (snake_case backend field names). */
type ThinkingStatePayload = Omit<ThinkingState, 'defaultEnabled' | 'defaultLevel' | 'levels'> & {
  success?: boolean;
  default_enabled?: boolean;
  default_level?: ThinkingLevel;
  levels?: ThinkingLevel[];
};

/**
 * Read the session's explicit thinking choice and the model's control mode.
 *
 * @param sessionId Session whose flag should be read.
 * @returns The current state; null fields = never set — the control must then
 *          display `defaultEnabled` / `defaultLevel`, never a hardcoded guess.
 */
export async function fetchThinkingState(sessionId: string): Promise<ThinkingState> {
  const res = await fetchApiPayload<ThinkingStatePayload>({
    url: '/sessions/thinking',
    opts: { session_id: sessionId },
    method: 'get'
  });
  return {
    mode: res.mode ?? 'on_off',
    enabled: res.enabled ?? null,
    level: res.level ?? null,
    defaultEnabled: res.default_enabled === true,
    defaultLevel: res.default_level ?? 'high',
    levels: res.levels ?? undefined,
    pending: res.pending === true
  };
}

/**
 * Read whether the session has a turn in flight.
 *
 * The composer's watchdog: the backend counts a turn as active while the
 * in-memory busy signal is set OR a QUEUED/CLAIMED input-queue row exists (a
 * normal chat stream only shows in the latter). Used to recover a client that
 * missed the turn's terminal frame, so the Stop state cannot stay on for ever.
 *
 * @param sessionId Session to ask about.
 * @returns True while a turn is running.
 */
export async function fetchTurnState(sessionId: string): Promise<boolean> {
  const res = await fetchApiPayload<{ success?: boolean; active?: boolean }>({
    url: '/sessions/turn_state',
    opts: { session_id: sessionId },
    method: 'get'
  });
  return res.active === true;
}

/**
 * Persist the session's explicit thinking choice.
 *
 * Switching is allowed at any moment: while a turn is in flight the choice is
 * parked and lands on the next turn (the running turn keeps its variant).
 *
 * @param sessionId Session whose flag should be written.
 * @param value Boolean for on_off models; 'low' | 'high' | 'max' for level models.
 * @returns Whether the choice was parked for the next turn.
 */
export async function setThinkingValue(sessionId: string, value: ThinkingValue): Promise<{ pending: boolean }> {
  const res = await fetchApiPayload<{ pending?: boolean }>({
    url: '/sessions/thinking',
    opts: { session_id: sessionId, value },
    method: 'put'
  });
  return { pending: res.pending === true };
}

/** A per-session override of the declarative thinking wire mapping. */
export interface CustomThinkingMapping {
  /** Dotted wire path written verbatim, e.g. `extra_body.thinking.type`. */
  wire_field: string;
  /** A known format name, or 'custom' (writes `wire_field`). */
  wire_format: string;
  /** Per-level wire value; null = the level does not exist for this model. */
  level_map: Partial<Record<ThinkingLevel, string | null>>;
  /** Optional per-level token headroom overrides. */
  thinking_budgets?: Record<string, number>;
}

/**
 * `GET /sessions/thinking/custom` — the session's mapping (null = built-in).
 * @param sessionId
 */
export async function fetchCustomThinkingMapping(
  sessionId: string
): Promise<{ mapping: CustomThinkingMapping | null; pending: boolean }> {
  const res = await fetchApiPayload<{
    mapping?: CustomThinkingMapping | null;
    pending?: boolean;
  }>({
    url: '/sessions/thinking/custom',
    opts: { session_id: sessionId },
    method: 'get'
  });
  return { mapping: res.mapping ?? null, pending: res.pending === true };
}

/**
 * `PUT /sessions/thinking/custom` — write the mapping, or null to clear it.
 * @param sessionId
 * @param mapping
 */
export async function setCustomThinkingMapping(
  sessionId: string,
  mapping: CustomThinkingMapping | null
): Promise<{ pending: boolean }> {
  const res = await fetchApiPayload<{ pending?: boolean }>({
    url: '/sessions/thinking/custom',
    opts: { session_id: sessionId, mapping },
    method: 'put'
  });
  return { pending: res.pending === true };
}

/** Session project directory: where the tools resolve relative paths against. */
export interface ProjectDirectoryState {
  /** The session's own binding; null = unbound (the process default applies). */
  directory: string | null;
  /** Where the tools actually resolve right now (binding, or the default). */
  effective: string;
  /** 'session' | 'env' | 'default' — which of the two is in effect. */
  source: string;
  /** A choice parked for the next turn boundary, or null. */
  pendingDirectory: string | null;
}

/**
 * Read the session's project directory.
 *
 * @param sessionId Session whose binding should be read.
 */
export async function fetchProjectDirectory(sessionId: string): Promise<ProjectDirectoryState> {
  const res = await fetchApiPayload<{
    directory?: string | null;
    effective?: string;
    source?: string;
    pending_directory?: string | null;
  }>({
    url: '/sessions/project',
    opts: { session_id: sessionId },
    method: 'get'
  });
  return {
    directory: res.directory ?? null,
    effective: res.effective ?? '',
    source: res.source ?? 'default',
    pendingDirectory: res.pending_directory ?? null
  };
}

/** The backend refused the switch because a plan owns this session's root. */
export class ProjectSwitchBlockedError extends Error {
  readonly code = 'active_plan';
  readonly status = 409;

  constructor(message: string) {
    super(message);
    this.name = 'ProjectSwitchBlockedError';
  }
}

/**
 * Bind (or clear, with ``null``) the session's project directory.
 *
 * While a turn is in flight the choice is parked and lands on the next turn;
 * the response reports ``pending`` so the control can show the clock icon.
 * While a *plan* (todolist / taskflow) is active the switch is refused by the
 * backend with 409 — the remaining steps would otherwise run against a new
 * root. The raw transport is deliberate: the standard JSON bridge collapses
 * non-2xx answers into a generic toast plus ``null``, losing both the status
 * and the server's public-safe explanation.
 *
 * @param sessionId Session whose binding should be written.
 * @param directory Absolute path, or null to unbind.
 * @returns The applied state, flagged ``pending`` when parked for the next turn.
 */
export async function setProjectDirectory(
  sessionId: string,
  directory: string | null
): Promise<{ ok: boolean; state: ProjectDirectoryState; pending: boolean }> {
  const response = await fetchApiRaw({
    url: '/sessions/project',
    method: 'put',
    contentType: 'application/json',
    body: JSON.stringify({ session_id: sessionId, directory })
  });

  let res: {
    ok?: boolean;
    directory?: string | null;
    effective?: string;
    source?: string;
    pending?: boolean;
    error?: string;
    message?: string;
  };
  try {
    res = (await response.json()) as typeof res;
  } catch {
    if (response.status === 409) {
      throw new ProjectSwitchBlockedError('A todolist or taskflow is active.');
    }
    throw new Error(`Project directory switch failed: HTTP ${response.status}`);
  }

  if (response.status === 409) {
    throw new ProjectSwitchBlockedError(res.message || 'A todolist or taskflow is active.');
  }
  if (!response.ok) {
    throw new Error(res.message || `Project directory switch failed: HTTP ${response.status}`);
  }

  return {
    ok: res.ok !== false,
    pending: res.pending === true,
    state: {
      directory: res.directory ?? null,
      effective: res.effective ?? '',
      source: res.source ?? 'default',
      pendingDirectory: res.pending ? (res.directory ?? null) : null
    }
  };
}

/**
 * Main-model override payload shapes.
 *
 * The override mirrors one entry of the environment-config MAIN_LLM list (a
 * saved profile: provider/model/base_url/api_key). The session runs on that
 * model from the NEXT turn on; the stored credential never echoes back —
 * ``has_api_key`` reports whether one is held.
 */
export interface SessionModelProfile {
  /** Client profile id (stable across the picker's entries). */
  id: string;
  /** Display label of the profile. */
  label: string;
  /** Provider id (`openai`, `zhipu`, ...); absent = keep the env provider. */
  provider?: string;
  /** Model / API name the backend calls. */
  model: string;
  /** Gateway base URL; absent = keep the env one. */
  base_url?: string;
  /** Gateway credential; absent = keep the env one. */
  api_key?: string;
  /** The model's context window (decimal string); absent = the env window. */
  context_window?: string;
  /**
   * Subagent-only output cap (decimal string, min 8192). Absent = 8192; the
   * backend also applies the default for legacy role profiles.
   */
  max_output_tokens?: string;
}

/** A stored override as returned by the backend (credential masked). */
export type SessionModelOverride = Omit<SessionModelProfile, 'api_key'> & {
  /** Whether the stored override carries a credential. */
  has_api_key?: boolean;
};

export interface SessionModelState {
  /** The session's override, or null while it follows the env config. */
  override: SessionModelOverride | null;
  /** The env-configured identity the "follow env config" entry stands for. */
  env_model: { provider: string | null; model: string | null };
  /** True when the choice was parked mid-turn and lands on the next turn. */
  pending?: boolean;
}

/**
 * Read the session's main-model override and the env-configured identity.
 *
 * @param sessionId Session whose override should be read.
 * @returns The current state; a null override = follow the environment config.
 */
export async function fetchSessionModel(sessionId: string): Promise<SessionModelState> {
  const res = await fetchApiPayload<SessionModelState & { success?: boolean }>({
    url: '/sessions/model',
    opts: { session_id: sessionId },
    method: 'get'
  });
  return {
    override: res.override ?? null,
    env_model: res.env_model ?? { provider: null, model: null },
    pending: res.pending === true
  };
}

/**
 * Persist (or clear, with null) the session's main-model override.
 *
 * @param sessionId Session whose model should change.
 * @param profile The chosen env-config profile, or null to follow the env config.
 * @returns The state the backend stored (override masked), for the control to mirror.
 */
export async function setSessionModel(
  sessionId: string,
  profile: SessionModelProfile | null
): Promise<SessionModelState> {
  const res = await fetchApiPayload<SessionModelState & { success?: boolean }>({
    url: '/sessions/model',
    opts: { session_id: sessionId, profile },
    method: 'put'
  });
  return {
    override: res.override ?? null,
    env_model: res.env_model ?? { provider: null, model: null },
    pending: res.pending === true
  };
}

/**
 * Session token-budget read model (``GET /sessions/budget``).
 *
 * ``cap`` is the effective NEXT-turn cap (a parked mid-turn choice included),
 * ``None``/0 = unlimited; ``used`` / ``cost`` accumulate across turns and
 * ``limited`` latches once the cap is reached.
 */
export interface TokenBudgetState {
  /** The session cap enforced on the next turn (inherited default included); null = unlimited. */
  cap: number | null;
  /** The session's OWN cap: null = never set (inherits), 0 = explicitly unlimited. */
  session_cap: number | null;
  /** The app-config default (`sherry.jsonc` TOKEN_BUDGET_DEFAULT_CAP; 0 = unlimited). */
  default_cap: number;
  /** Whether the session is inheriting `default_cap`. */
  inherited: boolean;
  used: number;
  cost: number;
  limited: boolean;
  pending: boolean;
  /** App-level master switch for the USD cap (System Config → App Config). */
  usd_enabled: boolean;
  /** The USD cap enforced on the next turn; null = no USD cap. */
  usd_cap: number | null;
  /** The session's OWN USD cap: null/0 = off, >0 = cap. */
  session_usd_cap: number | null;
  /** True once accumulated USD cost reached the cap. */
  usd_limited: boolean;
  /** A mid-turn USD-cap change was parked for the next turn. */
  usd_pending: boolean;
  /** Fraction of the USD cap at which the warning fires (0-1). */
  usd_warn_threshold: number;
  /** The per-turn cap enforced on the current/next turn; null = unlimited. */
  turn_cap: number | null;
  /** The session's OWN per-turn cap: null = inherits, 0 = explicitly unlimited. */
  session_turn_cap: number | null;
  /** The app-config default (`TOKEN_BUDGET_DEFAULT_TURN_CAP`; 0 = unlimited). */
  default_turn_cap: number;
  /** Whether the session is inheriting `default_turn_cap`. */
  inherited_turn: boolean;
  /** Current-turn totals: main + all descendants. */
  turn_used: number;
  turn_main_used: number;
  turn_child_used: number;
  turn_cost: number;
  turn_limited: boolean;
  turn_pending: boolean;
  turn_id: string;
}

/**
 * Normalize the HTTP budget payload (the bridge contract is always present).
 * @param res Raw payload, possibly null on a failed request.
 */
function toTokenBudgetState(res: Partial<TokenBudgetState> | null): TokenBudgetState {
  const cap = res?.cap;
  const sessionCap = res?.session_cap;
  const usdCap = res?.usd_cap;
  const sessionUsdCap = res?.session_usd_cap;
  const turnCap = res?.turn_cap;
  const sessionTurnCap = res?.session_turn_cap;
  return {
    cap: typeof cap === 'number' ? cap : null,
    session_cap: typeof sessionCap === 'number' ? sessionCap : null,
    default_cap: Number(res?.default_cap ?? 0),
    inherited: res?.inherited === true,
    used: Number(res?.used ?? 0),
    cost: Number(res?.cost ?? 0),
    limited: res?.limited === true,
    pending: res?.pending === true,
    usd_enabled: res?.usd_enabled === true,
    usd_cap: typeof usdCap === 'number' ? usdCap : null,
    session_usd_cap: typeof sessionUsdCap === 'number' ? sessionUsdCap : null,
    usd_limited: res?.usd_limited === true,
    usd_pending: res?.usd_pending === true,
    usd_warn_threshold: Number(res?.usd_warn_threshold ?? 0.8),
    turn_cap: typeof turnCap === 'number' ? turnCap : null,
    session_turn_cap: typeof sessionTurnCap === 'number' ? sessionTurnCap : null,
    default_turn_cap: Number(res?.default_turn_cap ?? 0),
    inherited_turn: res?.inherited_turn === true,
    turn_used: Number(res?.turn_used ?? 0),
    turn_main_used: Number(res?.turn_main_used ?? 0),
    turn_child_used: Number(res?.turn_child_used ?? 0),
    turn_cost: Number(res?.turn_cost ?? 0),
    turn_limited: res?.turn_limited === true,
    turn_pending: res?.turn_pending === true,
    turn_id: String(res?.turn_id ?? '')
  };
}

/**
 * Read the session's token cap, accumulated usage/cost and exhausted latch.
 * @param sessionId Session whose budget should be read.
 */
export async function fetchTokenBudget(sessionId: string): Promise<TokenBudgetState> {
  const res = await fetchApiPayload<Partial<TokenBudgetState> | null>({
    url: '/sessions/budget',
    opts: { session_id: sessionId },
    method: 'get'
  });
  return toTokenBudgetState(res);
}

/**
 * Persist the session's token caps (``null`` = inherit the app default).
 *
 * A change made while a turn runs is parked and lands on the next turn.
 * @param sessionId Session whose caps should change.
 * @param cap New session-wide cap in tokens, or null for the inherited default.
 * @param turnCap New per-turn cap in tokens, or null for the inherited default.
 * @param usdCap New session-wide USD cap, or null/0 to turn it off.
 */
export async function setTokenBudgetCap(
  sessionId: string,
  cap: number | null,
  turnCap?: number | null,
  usdCap?: number | null
): Promise<{ pending: boolean; turn_pending: boolean; usd_pending: boolean }> {
  const body: Record<string, unknown> = { session_id: sessionId, cap };
  if (turnCap !== undefined) body.turn_cap = turnCap;
  if (usdCap !== undefined) body.usd_cap = usdCap;
  const res = await fetchApiPayload<{
    pending?: boolean;
    turn_pending?: boolean;
    usd_pending?: boolean;
  }>({
    url: '/sessions/budget',
    opts: body,
    method: 'put'
  });
  return {
    pending: res.pending === true,
    turn_pending: res.turn_pending === true,
    usd_pending: res.usd_pending === true
  };
}

/**
 * Clear the session's accumulated usage/cost/latch, preserving the cap.
 * @param sessionId Session whose counters should reset.
 */
export async function resetTokenBudgetUsage(sessionId: string): Promise<TokenBudgetState> {
  const res = await fetchApiPayload<Partial<TokenBudgetState> | null>({
    url: '/sessions/budget/reset',
    opts: { session_id: sessionId },
    method: 'post'
  });
  return toTokenBudgetState(res);
}

/** One row of the session's trajectory ledger (`GET /sessions/{sid}/trajectory`). */
export interface TrajectoryEvent {
  event_id: string;
  turn_id: string;
  seq: number;
  /** Local time, second precision, no timezone suffix. */
  ts: string;
  kind: string;
  is_error: boolean;
  summary: string;
  payload: Record<string, unknown>;
}

/**
 * Read the session's trajectory ledger, newest events first on the wire (the
 * store orders by seq; the panel re-sorts by `(ts, seq, event_id)`).
 *
 * A failed request returns `null` so the panel can distinguish a read failure
 * from a session that genuinely has no events; an empty ledger is `[]`.
 * @param sessionId Session whose ledger to read.
 * @param opts turn filter / pagination.
 * @param opts.turnId
 * @param opts.limit
 * @param opts.offset
 */
export async function fetchTrajectory(
  sessionId: string,
  opts: { turnId?: string; limit?: number; offset?: number } = {}
): Promise<TrajectoryEvent[] | null> {
  const params = new URLSearchParams();
  if (opts.turnId) params.set('turn_id', opts.turnId);
  params.set('limit', String(opts.limit ?? 500));
  params.set('offset', String(opts.offset ?? 0));
  const res = await fetchApiPayload<{ events?: TrajectoryEvent[] } | null>({
    url: `/sessions/${encodeURIComponent(sessionId)}/trajectory?${params.toString()}`,
    method: 'get'
  });
  if (res === null) return null;
  return Array.isArray(res.events) ? res.events : [];
}
