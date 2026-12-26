/**
 * Typed payload shapes for the secondary-domain WS/ack frames that reach the
 * chat stream through the global mitt bus.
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
