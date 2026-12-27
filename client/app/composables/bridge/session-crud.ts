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
