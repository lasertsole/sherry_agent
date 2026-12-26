/**
 * Thinking, access-mode and session-model bridge calls.
 *
 * @module bridge/session-settings
 */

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
