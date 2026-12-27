/**
 * Project-directory and token-budget bridge calls.
 *
 * @module bridge/session-project
 */
import { fetchApiRaw } from '../requestApi';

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
