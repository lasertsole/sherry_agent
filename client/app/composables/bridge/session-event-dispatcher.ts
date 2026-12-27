/**
 * Session-scoped typed event dispatcher (F12/F13 step 1).
 *
 * Today the per-session agent socket fans secondary-domain frames and
 * transport lifecycle events out through a process-global mitt bus. Any
 * component subscribed to `ws:conn-loss` / `ws:system_notice` therefore sees
 * events belonging to OTHER sessions, and the payloads are untyped `any`.
 *
 * This module introduces the clean, session-scoped counterpart WITHOUT
 * changing any delivery path: `emitDomainEvent` keeps the existing global
 * `emit(...)` byte-for-byte, then mirrors the same event onto the owning
 * session's typed dispatcher when one is active. Consumers are migrated
 * per-domain onto this dispatcher (typed handler / session-scoped dispatcher
 * first, global mitt removed last).
 *
 * ## Layering rule (F12/F13)
 * 1. Core chat events (`chunk`, `turn_started`, `done`, `hitl_request`,
 *    `queued`, `terminal_bg_*`, `safety_filter`, `continue_ack`, `edit_ack`)
 *    -> typed `AgentSocketHandlers` callbacks in `agent-socket-types.ts`.
 * 2. Secondary-domain frames (`ws:todo_updated`, `ws:taskflow_updated`,
 *    `ws:system_notice`, `ws:search_backend_fallback`,
 *    `ws:model_download_updated`, `ws:model_retry`, `ws:load_warning`) and
 *    per-session transport lifecycle events (`ws:conn-loss`,
 *    `stream:reconnected`, `stream:reconnecting`, `stream:reconnect:failed`,
 *    `stream:resumed`, `ws:resumable`, `auth:session-lost`)
 *    -> this session-scoped typed dispatcher.
 * 3. The process-global mitt bus is a transition sink only; it is removed
 *    once no global consumer remains for a given event.
 *
 * @module bridge/session-event-dispatcher
 */
import mitt from 'mitt';
import { emit, type WsEventMap } from '../mitt';
import type {
  LoadWarningFrame,
  ModelDownloadUpdatedFrame,
  ModelRetryFrame,
  SearchBackendFallbackFrame,
  SystemNoticeFrame,
  TaskflowUpdatedFrame,
  TodoUpdatedFrame
} from './chat-frame-payloads';

/**
 * Domain + lifecycle events that originate from `SessionAgentSocket` or
 * `routeAgentFrame`. Picking from `WsEventMap` pins the emit-side payload
 * contract to the global bus so dual-emit can never drift between the paths.
 */
export type SessionDomainEventMap = Pick<
  WsEventMap,
  | 'auth:session-lost'
  | 'stream:reconnect:failed'
  | 'stream:reconnected'
  | 'stream:reconnecting'
  | 'stream:resumed'
  | 'ws:conn-loss'
  | 'ws:continue_ack'
  | 'ws:edit_ack'
  | 'ws:load_warning'
  | 'ws:model_download_updated'
  | 'ws:model_retry'
  | 'ws:resumable'
  | 'ws:search_backend_fallback'
  | 'ws:system_notice'
  | 'ws:taskflow_updated'
  | 'ws:todo_updated'
>;

/**
 * Named payloads for the consumer side of the dispatcher (F12 step 2).
 * Lifecycle / ack keys reuse their existing `chat-frame-payloads.ts` shapes
 * (via `WsEventMap`); the 7 secondary-domain frames now have named shapes
 * too, so consumers can subscribe without anonymous `as {...}` casts.
 * Same key set as {@link SessionDomainEventMap}.
 */
export type SessionDomainPayloadMap = Pick<
  WsEventMap,
  | 'auth:session-lost'
  | 'stream:reconnect:failed'
  | 'stream:reconnected'
  | 'stream:reconnecting'
  | 'stream:resumed'
  | 'ws:conn-loss'
  | 'ws:continue_ack'
  | 'ws:edit_ack'
  | 'ws:resumable'
> & {
  'ws:todo_updated': TodoUpdatedFrame;
  'ws:load_warning': LoadWarningFrame;
  'ws:taskflow_updated': TaskflowUpdatedFrame;
  'ws:model_retry': ModelRetryFrame;
  'ws:model_download_updated': ModelDownloadUpdatedFrame;
  'ws:search_backend_fallback': SearchBackendFallbackFrame;
  'ws:system_notice': SystemNoticeFrame;
};

/** Typed, session-scoped counterpart of the global mitt bus. */
export interface SessionEventDispatcher {
  readonly sessionId: string;
  on<K extends keyof SessionDomainPayloadMap>(type: K, handler: (payload: SessionDomainPayloadMap[K]) => void): void;
  off<K extends keyof SessionDomainPayloadMap>(type: K, handler: (payload: SessionDomainPayloadMap[K]) => void): void;
  emit<K extends keyof SessionDomainEventMap>(type: K, payload: SessionDomainEventMap[K]): void;
}

/** Registry: at most one dispatcher per socket session id. */
const dispatchers = new Map<string, SessionEventDispatcher>();

function createSessionEventDispatcher(sessionId: string): SessionEventDispatcher {
  const emitter = mitt<SessionDomainEventMap>();
  return {
    sessionId,
    on: emitter.on,
    off: emitter.off,
    emit: emitter.emit
  };
}

/**
 * Acquire (or create) the typed dispatcher for one session.
 * @param sessionId
 */
export function acquireSessionDispatcher(sessionId: string): SessionEventDispatcher {
  const key = sessionId || 'default';
  const existing = dispatchers.get(key);
  if (existing) return existing;
  const created = createSessionEventDispatcher(key);
  dispatchers.set(key, created);
  return created;
}

/**
 * Release one session's dispatcher (called by `SessionAgentSocket.dispose`).
 * @param sessionId
 */
export function releaseSessionDispatcher(sessionId: string): void {
  dispatchers.delete(sessionId || 'default');
}

/** Close every session dispatcher (app teardown / tests). */
export function closeAllSessionDispatchers(): void {
  dispatchers.clear();
}

/**
 * Emit one domain/lifecycle event on the global bus AND, in parallel, on the
 * owning session's typed dispatcher. Global delivery is unchanged: step 1
 * adds a second sink without removing or reordering the first.
 * @param sessionId
 * @param type
 * @param payload
 */
export function emitDomainEvent<K extends keyof SessionDomainEventMap>(
  sessionId: string,
  type: K,
  payload: SessionDomainEventMap[K]
): void {
  emit(type, payload);
  dispatchers.get(sessionId || 'default')?.emit(type, payload);
}
