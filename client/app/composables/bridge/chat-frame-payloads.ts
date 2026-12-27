/**
 * Typed payload shapes for the secondary-domain WS/ack frames that reach the
 * chat stream through the global mitt bus or the session-scoped dispatcher.
 *
 * `agent-socket-frames.ts` emits camelCase payloads for these frames; the
 * chat orchestrator used to re-declare an anonymous inline `as {...}` cast for
 * every handler. Owning the shapes here removes the duplicated casts without
 * changing the runtime narrowing (an object is passed through, anything else
 * becomes `{}`).
 */

/**
 * Narrow an untyped mitt payload to a frame shape without throwing.
 * @param event
 */
export function narrowFrame<T>(event: unknown): Partial<T> {
  return (typeof event === 'object' && event !== null ? event : {}) as Partial<T>;
}

/** `stream:reconnecting` frame (emitted by `SessionAgentSocket`). */
export interface StreamReconnectingPayload {
  sessionId?: string;
  attempt?: number;
  maxAttempts?: number;
}

/** `stream:resumed` frame (emitted by `agent-socket-frames.ts`). */
export interface StreamResumedPayload {
  sessionId?: string;
  status?: string;
  text?: string;
  hasReasoning?: boolean;
  seq?: number;
  turnId?: string;
  turnNum?: number;
}

/** `ws:resumable` frame. */
export interface ResumablePayload {
  sessionId?: string;
}

/** `ws:continue_ack` frame. */
export interface ContinueAckPayload {
  sessionId?: string;
  ok?: boolean;
  reason?: string | null;
}

/** `ws:edit_ack` frame. */
export interface EditAckPayload {
  sessionId?: string;
  ok?: boolean;
  reason?: string | null;
  rollbackSkipped?: boolean;
}

/**
 * Secondary-domain WS frames (F12 step 2). These are the raw frames re-emitted
 * from `routeAgentFrame` onto the session-scoped dispatcher (and, during the
 * transition, the global mitt bus). Shapes are intentionally optional/nullable
 * to mirror the passthrough contract: consumers narrow with `narrowFrame<T>`.
 */

/** `ws:todo_updated` frame: the session's todo snapshot. */
export interface TodoUpdatedFrame {
  event?: 'todo_updated';
  session_id?: string | null;
  content?: { todos?: unknown };
}

/** `ws:taskflow_updated` frame: flow progress snapshot. */
export interface TaskflowUpdatedFrame {
  event?: 'taskflow_updated';
  session_id?: string | null;
  content?: Record<string, unknown>;
}

/** `ws:system_notice` frame: a transient in-chat notice card. */
export interface SystemNoticeFrame {
  event?: 'system_notice';
  session_id?: string | null;
  content?: { title?: string; content?: string; level?: string; source?: string };
}

/** `ws:search_backend_fallback` frame: a best-effort downgrade notice. */
export interface SearchBackendFallbackFrame {
  event?: 'search_backend_fallback';
  session_id?: string | null;
  content?: { backend?: string; reason?: string; message?: string; cooldown_seconds?: number };
}

/** `ws:model_download_updated` frame: local model/embedder download progress. */
export interface ModelDownloadUpdatedFrame {
  event?: 'model_download_updated';
  session_id?: string | null;
  content?: Record<string, unknown>;
}

/** `ws:model_retry` frame: model-call retry loop state. */
export interface ModelRetryFrame {
  event?: 'model_retry';
  session_id?: string | null;
  content?: Record<string, unknown>;
}

/** `ws:load_warning` frame: SUBAGENT lane load-gate deferral notice. */
export interface LoadWarningFrame {
  event?: 'load_warning';
  session_id?: string | null;
  content?: Record<string, unknown>;
}
