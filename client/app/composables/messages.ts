import type { MultiModalMessage } from '@/types/message';
import { describeError } from '@/utils/describe-error';
import type { Response } from '@/types/response';
import type { SessionRecord } from '@/pages/home/type';
import type {
  OnChunkCallback,
  OnDoneCallback,
  OnHitlCallback,
  OnQueuedCallback,
  HitlInterruptData,
  HitlResponse
} from './bridge';
import type { CachedMessage } from './db';
import { logUtil } from '~/utils/log';

/** One row of the `GET /sessions` list (server/trigger/http/messages.py). */
interface SessionListRow {
  session_id: string;
  /** True creation time = first message (YYYYMMDDHHmmss). */
  created_time?: string;
  /** Last activity = newest message (YYYYMMDDHHmmss). */
  last_time: string;
  title: string;
  /** Bound project root; empty string when the session has no binding. */
  projectDir?: string;
}

/**
 * Narrow guard for a JSON object payload (mirrors `ws-message.ts::isWsObjectFrame`,
 * for HTTP bodies): envelope fields must only be read off a real record.
 * @param value Any resolved payload value.
 */
function isJsonObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/**
 * Runtime guard for the pending-interrupt payload (style).
 *
 * The server answers with the interrupt object itself, the legacy `{ data }`
 * envelope, or the literal text `"None"` (Python None) when nothing is pending.
 * Any other shape cannot produce a usable approval card, so it is rejected here
 * instead of being force-cast.
 * @param value Candidate payload (after envelope unwrapping).
 */
function isPendingInterrupt(value: unknown): value is HitlInterruptData {
  return isJsonObject(value) && value['None'] !== true;
}

/**
 * Controller returned by `postAgentStream`: a standard `AbortController` extended with
 * the HITL decision sender of the underlying stream (present only while the browser
 * WebSocket is still open; absent in Tauri mode).
 */
export interface ChatController extends AbortController {
  sendHitlResponse?: (response: HitlResponse) => void;
  /**
   * Client-generated protocol `msg_id` of this send (frozen protocol). Used by
   * the page to correlate `turn_started.message_ids` / `queued.message_id` back
   * to the local turn, so a batch of queued sends collapses into one reply.
   */
  msgId?: string;
}

/**
 * Event name for "abort streaming generation" when a session is deleted.
 *
 * When a session is deleted while its `[sid].vue` is still cached by KeepAlive (especially a
 * non-active session), its WebSocket streaming generation may still be running in the background,
 * continuously pushing content into the deleted session's chat state. The deleting side
 * (home/index.vue) broadcasts this event via mitt (the payload is the session id), and the
 * corresponding `[sid].vue` instance listens for it and aborts its AbortController to stop the
 * streaming generation.
 *
 * This event is broadcast purely within frontend memory; it triggers no server calls and
 * introduces no new dependencies.
 */
export const SESSION_ABORT_STREAM_EVENT = 'session:abort-stream';

const MAX_TURN_PAGE_SIZE = 200;

/** The running turn's snapshot returned alongside a history page. */
export interface ActiveTurnSnapshot {
  text: string;
  has_reasoning: boolean;
  /** Per-turn frame seq at which the snapshot was read. */
  seq: number;
  turn_id: string;
  /** The next persisted turn number (display/row key when available). */
  turn_num?: number;
}

/** A history page plus the optional running-turn snapshot. */
export interface HistoryPageResult {
  messages: CachedMessage[];
  activeTurn: ActiveTurnSnapshot | null;
}

/**
 * Normalize the server's active_turn object (fail-closed on a malformed value).
 * @param value
 */
function normalizeActiveTurn(value: unknown): ActiveTurnSnapshot | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null;
  const raw = value as Record<string, unknown>;
  if (typeof raw.text !== 'string') return null;
  return {
    text: raw.text,
    has_reasoning: raw.has_reasoning === true,
    seq: typeof raw.seq === 'number' ? raw.seq : 0,
    turn_id: typeof raw.turn_id === 'string' ? raw.turn_id : '',
    turn_num: typeof raw.turn_num === 'number' ? raw.turn_num : undefined
  };
}

/**
 * Fetch one history page (cache + server increment), optionally with the
 * running turn's text snapshot in the SAME round trip.
 * @param session_id
 * @param min_turn_num
 * @param turn_page_size
 * @param turn_page_num
 * @param includeActiveTurn
 */
async function fetchHistoryPage(
  session_id: string,
  min_turn_num: number,
  turn_page_size: number,
  turn_page_num: number,
  includeActiveTurn: boolean
): Promise<HistoryPageResult> {
  // A blocked/corrupt/quota-exceeded IndexedDB must not make the session
  // unopenable: cache reads are an optimisation, the server is authoritative.
  let cached: CachedMessage[] = [];
  try {
    cached = await readCachedMessages(session_id);
  } catch (e) {
    logUtil.e('[messages] cache read failed, using server only:', session_id, e);
  }
  // Use the max turn_num of the existing local cache as min_turn_num,
  // requesting from the server only the newer turns missing from the cache;
  // but the caller-provided min_turn_num takes precedence (usable to override the cache max,
  // e.g. to load earlier history or a specified range).
  let cachedMinTurn = 0;
  try {
    cachedMinTurn = await cachedMaxTurnNum(session_id);
  } catch (e) {
    logUtil.e('[messages] cached max turn read failed, starting from the server:', session_id, e);
  }
  // The server requires min_turn_num >= 1; when the cache is empty (no max turn), use the
  // caller-provided value, but still clamp it to >= 1 (0 would be rejected by the server's
  // Pydantic validation).
  const effectiveMinTurn = cachedMinTurn > min_turn_num ? cachedMinTurn : Math.max(min_turn_num, 1);

  try {
    const res = await fetchApi<
      | CachedMessage[]
      | { messages?: CachedMessage[]; active_turn?: unknown; data?: CachedMessage[] }
      | Response<CachedMessage[]>
    >({
      url: '/get_history_by_turn_page',
      opts: {
        session_id,
        min_turn_num: effectiveMinTurn,
        turn_page_size: Math.min(Math.max(turn_page_size, 1), MAX_TURN_PAGE_SIZE),
        turn_page_num,
        ...(includeActiveTurn ? { include_active_turn: 1 } : {})
      },
      method: 'get'
    });
    // null = request failed: fall back to the local cache, same as the catch below.
    if (res === null) return { messages: cached, activeTurn: null };

    // The default response is a plain row array. With include_active_turn it is
    // {messages, active_turn}; the legacy {data} envelope is tolerated too.
    let fetched: CachedMessage[] = [];
    let activeTurn: ActiveTurnSnapshot | null = null;
    if (Array.isArray(res)) {
      fetched = res;
    } else if ('messages' in res || 'active_turn' in res) {
      fetched = res.messages ?? [];
      activeTurn = normalizeActiveTurn(res.active_turn);
    } else {
      fetched = res.data || [];
    }

    // Write to the cache (bulkPut deduplicates by the id primary key). A
    // failing write (quota/corrupt DB) must not discard the rows just fetched.
    try {
      await cacheMessages(fetched);
    } catch (e) {
      logUtil.e('[messages] cache write failed, returning server rows anyway:', session_id, e);
    }

    return { messages: mergeDedup(cached, fetched), activeTurn };
  } catch (e) {
    logUtil.e('[messages] history fetch failed, using cache:', session_id, e);
    // When the server request fails, fall back to returning the local cache to guarantee offline availability
    return { messages: cached, activeTurn: null };
  }
}

/**
 * Request a plain history page (existing callers keep this array contract).
 * @param session_id
 * @param min_turn_num
 * @param turn_page_size
 * @param turn_page_num
 */
export async function get_history_by_turn_page(
  session_id: string,
  min_turn_num: number,
  turn_page_size: number,
  turn_page_num: number
): Promise<CachedMessage[]> {
  return (await fetchHistoryPage(session_id, min_turn_num, turn_page_size, turn_page_num, false)).messages;
}

/**
 * Request a history page together with the running turn's snapshot.
 * @param session_id
 * @param min_turn_num
 * @param turn_page_size
 * @param turn_page_num
 */
export async function get_history_page_with_active_turn(
  session_id: string,
  min_turn_num: number,
  turn_page_size: number,
  turn_page_num: number
): Promise<HistoryPageResult> {
  return fetchHistoryPage(session_id, min_turn_num, turn_page_size, turn_page_num, true);
}

/**
 * Merge the cached and server-returned messages for a session, deduplicate by `id`, and return
 * sorted by `turn_num` ascending.
 * @param cached
 * @param fetched
 */
function mergeDedup(cached: CachedMessage[], fetched: CachedMessage[]): CachedMessage[] {
  const seen = new Map<number, CachedMessage>();
  for (const m of cached) seen.set(m.id, m);
  for (const m of fetched) seen.set(m.id, m); // Server data overrides cache rows with the same id
  return [...seen.values()].sort((a, b) => a.turn_num - b.turn_num || a.id - b.id);
}

/**
 * Fetch one page of OLDER history for scroll-up pagination.
 *
 * Distinct from `get_history_by_turn_page`, whose `min_turn_num` resolves to
 * the local cache's MAX turn (an incremental-refresh contract that can never
 * reach older turns). The server pages BACKWARD FROM THE NEWEST TURN
 * (`page = 1` is the newest window; `min_turn_num` is only a lower clamp), so
 * this asks for the page whose window covers the turns just below
 * `before_turn` and returns only rows strictly older than it.
 *
 * @param session_id Session ID
 * @param before_turn Exclusive upper bound: fetch turns strictly below this number.
 * @param newest_turn The newest loaded turn (the server counts pages from it).
 * @param turn_page_size Turns per page (clamped to 1-200, mirroring the server cap).
 * @returns `{ rows, exhausted }` — rows ascending by turn ([] when the session
 *          start was reached), or `null` when the request FAILED (retryable;
 *          never treat a failure as "no more history").
 */
export async function get_older_history_page(
  session_id: string,
  before_turn: number,
  newest_turn: number,
  turn_page_size: number
): Promise<{ rows: CachedMessage[]; exhausted: boolean } | null> {
  const size = Math.min(Math.max(turn_page_size, 1), MAX_TURN_PAGE_SIZE);
  // The page whose window ends at (or just above) `before_turn - 1` while
  // covering it: floor keeps the window's tail overlapping the loaded range,
  // so no turn can fall into a gap between pages.
  const page = Math.max(Math.floor((newest_turn - before_turn + 1) / size), 0) + 1;
  try {
    const res = await fetchApi<CachedMessage[] | Response<CachedMessage[]>>({
      url: '/get_history_by_turn_page',
      opts: { session_id, min_turn_num: 1, turn_page_size: size, turn_page_num: page },
      method: 'get'
    });
    if (res === null) return null;
    const fetched: CachedMessage[] = Array.isArray(res) ? res : res.data || [];
    const older = fetched.filter(m => m.turn_num > 0 && m.turn_num < before_turn);
    if (!older.length) return { rows: [], exhausted: true };
    await cacheMessages(older);
    const turns = new Set(older.map(m => m.turn_num));
    return {
      rows: older.sort((a, b) => a.turn_num - b.turn_num || a.id - b.id),
      exhausted: turns.size < size || Math.min(...turns) <= 1
    };
  } catch {
    return null;
  }
}

/**
 * Clear session history
 * @param session_id Session ID
 * @returns {Promise<boolean>} Returns true when cleared successfully
 */
export async function clearSession(session_id: string): Promise<boolean> {
  try {
    await fetchApi({
      url: '/sessions',
      opts: { session_id },
      method: 'delete'
    });
    await clearCachedSession(session_id);
    return true;
  } catch {
    return false;
  }
}

/**
 * Fetch the full session list from the server, sorted by most recent activity descending.
 *
 * Corresponds to the server's GET /sessions (server/trigger/http/messages.py), which returns
 * ``[{session_id, last_time, title}]``. Here it is mapped to the frontend's ``SessionRecord``.
 *
 * @returns {Promise<SessionRecord[]>} Array of session records; an empty array is returned when the request fails
 */
export async function getSessionList(): Promise<SessionRecord[]> {
  try {
    const res = await fetchApi<SessionListRow[] | Response<SessionListRow[]>>({
      url: '/sessions',
      method: 'get'
    });
    // null = the request failed: same fallback as the catch below.
    if (res === null) return [];
    // The server's /sessions directly returns an array, not a { data: [...] } wrapper object.
    // Compatibility handling here: if the response itself is an array, use it directly;
    // otherwise fall back to reading res.data.
    const rows: SessionListRow[] = Array.isArray(res) ? res : res.data || [];
    return rows.map(row => ({
      id: row.session_id,
      title: row.title ?? row.session_id,
      // Render the TRUE creation time (first message), not the last activity.
      // `created_time` is optional for backward compatibility with an older
      // backend that only sent `last_time`; in that case fall back to it so
      // the list never regresses to a blank label.
      createTime: row.created_time || row.last_time,
      lastTime: row.last_time,
      projectDir: row.projectDir || ''
    }));
  } catch {
    // Return an empty list when the request fails, to avoid blocking the session list from loading
    return [];
  }
}

/**
 * Query whether the specified session has a pending HITL interrupt awaiting human approval.
 *
 * Corresponds to the server's GET /get_pending_interrupt (server/trigger/http/messages.py).
 * The server re-pushes `{tool_name, tool_args, description, allowed_decisions}` from the LangGraph
 * checkpoint, and returns null when there is no interrupt. Used to re-raise the pending approval
 * card after a session switch/page refresh/browser restart/server restart.
 *
 * @param session_id Session ID
 * @returns The pending HITL interrupt data; null when there is no interrupt or the request fails
 */
export async function getPendingInterrupt(session_id: string): Promise<HitlInterruptData | null> {
  try {
    const res = await fetchApi<HitlInterruptData>({
      url: '/get_pending_interrupt',
      opts: { session_id },
      method: 'get'
    });
    if (res == null) return null;
    // The server directly returns the interrupt object (or null) without a { data } wrapper;
    // compatibility handled here.
    const data = isJsonObject(res) ? (res['data'] ?? res) : res;
    // Compatibility fallback: the server may return the literal string "None" (Python None) as
    // text/plain, which ofetch will not JSON-parse; in that case data is a truthy string that must
    // be treated as "no interrupt", otherwise an invalid HITL card with an entirely empty tool_name
    // pops up (notably triggered right away on an empty session).
    return isPendingInterrupt(data) ? data : null;
  } catch (error) {
    // When the request fails (the session may have been cleared / the backend is not running),
    // silently treat it as no interrupt and do not block chat.
    logUtil.e('[getPendingInterrupt] Failed to query pending approval interrupt:', error);
    return null;
  }
}

/**
 * Stream the AI reply via the unified streaming pathway
 * (corresponds to server/trigger/ws/messages.py `/sessions/agent/ws`)
 *
 * In browser mode, streaming chunks are received over the WebSocket; in Tauri mode, via IPC +
 * Tauri Events.
 *
 * @param session_id Session ID
 * @param multi_modal_message User input { text, image_base64_list?, audio_bytes_list?, video_bytes_list? }
 * @param onData Per-chunk text callback (carries the semantic type: text / tool_start / tool_end)
 * @param onDone Stream-end callback
 * @param onError Error callback
 * @param onHitl HITL interrupt callback
 * @param onQueued Queued callback (backend enqueued the message because the session is busy)
 * @param msgId Optional client-generated protocol `msg_id` (a UUID is generated when omitted)
 * @returns {ChatController} The caller can abort the request via controller.abort()
 */
export function postAgentStream(
  session_id: string,
  multi_modal_message: MultiModalMessage,
  onData: OnChunkCallback,
  onDone?: OnDoneCallback,
  onError?: (err: unknown) => void,
  onHitl?: OnHitlCallback,
  onQueued?: OnQueuedCallback,
  msgId?: string
): ChatController {
  const controller: ChatController = new AbortController();
  let stopFn: (() => void) | null = null;

  // Frozen protocol: every send carries a client-generated `msg_id`. The server
  // echoes it on `queued` and lists it in `turn_started` / `done` / `error` /
  // `stopped`, letting the persistent socket resolve the right pending send.
  const resolvedMsgId = msgId ?? generateMsgId();
  controller.msgId = resolvedMsgId;

  // Bridge to the unified streaming entry of bridge (browser WS / Tauri IPC).
  const { controller: stream, promise } = streamChatMessage(
    {
      session_id,
      msg_id: resolvedMsgId,
      origin: 'user',
      text: multi_modal_message.text ?? '',
      image_base64_list: multi_modal_message.image_base64_list,
      audio_bytes_list: multi_modal_message.audio_bytes_list,
      video_bytes_list: multi_modal_message.video_bytes_list
    },
    onData,
    onHitl,
    onDone,
    onQueued
  );
  stopFn = () => stream.abort();
  controller.sendHitlResponse = stream.sendHitlResponse ?? undefined;

  // User-initiated abort → trigger the stream stop
  controller.signal.addEventListener('abort', () => stopFn?.());

  promise
    .then(() => {
      // onDone is uniformly triggered by streamChatMessage when the stream ends normally
      // (carrying model metadata); it is not called again here, to avoid the callback firing
      // twice in browser WS mode.
    })
    .catch(err => {
      // A user-initiated abort (abort/stop) is not a business error and does not trigger onError
      const message = describeError(err);
      if (message === 'aborted') {
        controller.abort();
        return;
      }
      onError?.(err);
    });

  return controller;
}

/** Generate a protocol `msg_id` (RFC4122 v4 UUID, with a non-crypto fallback). */
function generateMsgId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  return `msg-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}
