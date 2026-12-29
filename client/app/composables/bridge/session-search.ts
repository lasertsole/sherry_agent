/**
 * Web-search backend and context inspection bridge calls.
 *
 * @module bridge/session-search
 */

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
