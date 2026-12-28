import mitt from 'mitt';

/**
 * Typed event map for the process-wide mitt bus.
 *
 * Keys are enumerated explicitly so a mistyped event name (e.g.
 * `ws:todo_updaed`) fails typecheck instead of silently never firing. Payloads
 * stay `any` to keep every existing emitter/handler compatible — this is a
 * type-level guard on event NAMES, not a runtime change.
 *
 * Ownership groups (F16):
 * - transport / socket lifecycle: `ws:*`, `stream:*`, `auth:session-lost`
 * - session & composer UI signals: `session:*`, `chat:*`
 * The two groups share one bus for now; separating them is F12/F13 work.
 *
 * Layering rule (F12/F13): this bus is a transition sink for secondary-domain
 * frames and socket lifecycle events. New consumers should subscribe to the
 * session-scoped typed dispatcher in `bridge/session-event-dispatcher.ts`
 * (or the typed `AgentSocketHandlers` for core chat events); global `emit`
 * calls are removed per-domain once no global consumer remains.
 */
/* eslint-disable @typescript-eslint/no-explicit-any */
export type WsEventMap = {
  // -- transport / socket lifecycle ---------------------------------------
  'auth:session-lost': any;
  'stream:reconnect:failed': any;
  'stream:reconnected': any;
  'stream:reconnecting': any;
  'stream:resumed': any;
  'ws:conn-loss': any;
  'ws:connected': any;
  'ws:continue_ack': any;
  'ws:disconnected': any;
  'ws:edit_ack': any;
  'ws:heartbeat_timeout': any;
  'ws:load_warning': any;
  'ws:message': any;
  'ws:model_download_updated': any;
  'ws:model_retry': any;
  'ws:notification': any;
  'ws:reconnected': any;
  'ws:resumable': any;
  'ws:search_backend_fallback': any;
  'ws:send': any;
  'ws:subagent_ended': any;
  'ws:subagent_spawned': any;
  'ws:subagents:connected': any;
  'ws:subagents:disconnected': any;
  'ws:subagents:message': any;
  'ws:subagents:ready': any;
  'ws:system_notice': any;
  'ws:taskflow_updated': any;
  'ws:todo_updated': any;
  // -- session & composer UI signals --------------------------------------
  'chat:add-image': any;
  'chat:file-mention': any;
  'session:abort-stream': any;
  'session:created': any;
  'session:project-dir-changed': { sessionId: string };
};
/* eslint-enable @typescript-eslint/no-explicit-any */

const emitter = mitt<WsEventMap>();
export const emit = emitter.emit;
export const on = emitter.on;
export const off = emitter.off;

declare global {
  interface Window {
    /** Playwright test hook: inject mitt events directly (development builds only). */
    __emitTest?: typeof emit;
  }
}

// Expose a test hook in development only: allows tools like Playwright to inject events directly
// into the mitt bus (e.g. ws:notification). In production builds (import.meta.env.DEV === false),
// no global variable is injected.
if (import.meta.env.DEV) {
  window.__emitTest = emit;
}
