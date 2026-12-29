/**
 * Streamed-chunk rendering slice: merges chunks of one semantic type into the
 * session page's message list and marks unfinished tool cards as failed.
 */
import type { Ref } from 'vue';
import type { AgentChunkType } from './bridge';
import { CHAT_ROLE } from '@/types/chat-role';
import type { MessageItem } from '../pages/home/type';
import type { DraftPersistence } from './use-draft-persistence';

/** Tool-call metadata carried by tool_result chunks. */
export interface StreamChunkMeta {
  tool_id?: string;
  turn_id?: string;
  tool_name?: string;
  args?: Record<string, unknown>;
  error?: boolean;
  /** Tool execution duration in ms, from the backend's monotonic measurement. */
  duration_ms?: number | null;
}

/**
 * Record the earliest end instant for a tool row: `tool_end` and `tool_result`
 * arrive in an unspecified order, and taking the LAST one would push the end
 * time later than the tool actually finished, inflating the duration.
 * @param row
 */
function noteToolEnded(row: MessageItem): void {
  const now = Date.now();
  if (row.toolEndedAtMs === undefined || now < row.toolEndedAtMs) {
    row.toolEndedAtMs = now;
  }
}

/** Per-chunk-type context shared by every CHUNK_HANDLERS entry. */
interface ChunkHandlerContext {
  /** Session id */
  sid: string;
  /** Chunk body (the text for text/reasoning, the tool name for tool_start, the result text for tool_result) */
  content: string;
  /** This turn's turn number (new messages are written into this turn) */
  turnNum: number;
  /** Whether the chunk belongs to an "active draft turn" (created on send, removed after onDone/error/stop) */
  isActiveDraft: boolean;
  /** Tool call metadata (only present for tool_result) */
  meta?: StreamChunkMeta;
}

/** Explicit return surface of useStreamChunks(). */
type UseStreamChunksReturn = {
  appendStreamChunk: (
    sid: string,
    content: string,
    type: AgentChunkType,
    turnNum: number,
    meta?: StreamChunkMeta
  ) => void;
  markRunningToolsFailed: () => void;
  flushPendingText: () => void;
  markStreamingFinished: (turnNum: number) => void;
};

/**
 * Create the streamed-chunk rendering slice for one session page.
 *
 * @param chatMessages The page's message list (single source of truth)
 * @param allocateTempId Temporary id allocator (large negative, creation-ordered)
 * @param drafts Draft persistence slice (chunk handlers persist at branch-specific cadence)
 */
export function useStreamChunks(
  chatMessages: Ref<MessageItem[]>,
  allocateTempId: () => number,
  drafts: Pick<DraftPersistence, 'scheduleDraftWrite' | 'commitDraftTurn' | 'isDraftTurnActive'>
): UseStreamChunksReturn {
  /**
   * Index of the LAST row belonging to `turnNum`, or `-1` when the turn has none.
   *
   * A turn's rows are not always at the array tail: a send issued while the
   * session is busy appends its optimistic bubbles immediately (they appear in
   * the queue), so a LATER turn's rows can sit after this turn's own. Every
   * streamed write must therefore resolve its target BY TURN — a "the tail is
   * my row" check silently misfires and scatters one turn's rows (live-verified:
   * text and token meta ended up on different rows of the same turn).
   * @param turnNum
   */
  const lastSameTurnIdx = (turnNum: number): number => {
    for (let i = chatMessages.value.length - 1; i >= 0; i--) {
      if (chatMessages.value[i]?.turn_num === turnNum) return i;
    }
    return -1;
  };

  /**
   * The turn's trailing AI row — the row that receives this turn's streamed
   * content (text / reasoning), or `undefined` when a new one must be created.
   * @param turnNum
   */
  const sameTurnTailAi = (turnNum: number): MessageItem | undefined => {
    const idx = lastSameTurnIdx(turnNum);
    const row = idx >= 0 ? chatMessages.value[idx] : undefined;
    return row && row.role === CHAT_ROLE.AI ? row : undefined;
  };

  /**
   * Create a new AI message of the given turn and place it right after that
   * turn's last row (appending at the array end would separate it from its own
   * turn when a later turn's bubbles already sit there).
   * @param sid
   * @param turnNum
   */
  const pushAiMessage = (sid: string, turnNum: number): MessageItem => {
    const msg: MessageItem = {
      session_id: sid,
      role: CHAT_ROLE.AI,
      content: '',
      reasoning: '',
      id: allocateTempId(),
      turn_num: turnNum,
      timestamp: new Date().toISOString(),
      // Live row of a running turn: the bubble renders only its tail while it
      // grows (see ChatBox.renderedBubbleContent) until the turn settles.
      streaming: true
    };
    const idx = lastSameTurnIdx(turnNum);
    if (idx >= 0) chatMessages.value.splice(idx + 1, 0, msg);
    else chatMessages.value.push(msg);
    return msg;
  };

  /**
   * Find the index of the most recent TOOL message of the given turn.
   * @param turnNum
   */
  const findSameTurnToolIdx = (turnNum: number): number => {
    for (let i = chatMessages.value.length - 1; i >= 0; i--) {
      const row = chatMessages.value[i];
      if (!row) continue;
      if (row.role === CHAT_ROLE.TOOL && row.turn_num === turnNum) return i;
    }
    return -1;
  };

  /**
   * Resolve which TOOL row a tool_end/tool_result frame belongs to.
   *
   * Position alone is NOT identity: one assistant message may declare N tool
   * calls, and the backend emits all N `tool_start` frames during that
   * message's own streaming (messages mode, `stream_dispatch.py` tool_start) and
   * only afterwards their `tool_end`/`tool_result` frames (updates mode) — so
   * "the turn's last tool row" is the LAST-DECLARED call, not the one that just
   * finished. Pairing by `toolId` fixes that.
   *
   * The positional fallback is load-bearing, not legacy: history rows carry no
   * toolId, and the HITL resume path delivers a `tool_result` whose card belongs
   * to the previous turn.
   * @param turnNum
   * @param toolId Tool-call id from the frame metadata, when it has one
   */
  const findToolRowIdx = (turnNum: number, toolId?: string): number => {
    if (toolId) {
      for (let i = chatMessages.value.length - 1; i >= 0; i--) {
        const row = chatMessages.value[i];
        if (!row) continue;
        if (row.role === CHAT_ROLE.TOOL && row.turn_num === turnNum && row.toolId === toolId) {
          return i;
        }
      }
    }
    return findSameTurnToolIdx(turnNum);
  };

  /**
   * Streamed text/reasoning is buffered here and applied ONCE PER FRAME.
   *
   * Applying every chunk immediately re-rendered the whole (growing) bubble —
   * markdown-it + DOMPurify over the full text, O(n²) across a long answer —
   * and the virtual list re-measured on each paint (the ResizeObserver storm
   * seen on a 2000-line stream, which could wedge the page mid-turn and leave
   * the composer frozen on Stop). Buffering per (turn, channel) and flushing on
   * an animation frame keeps the rendered result identical while the state
   * updates drop from one-per-chunk to at most one-per-frame. Tool chunks flush
   * first, so the interleaving with tool cards never changes.
   */
  const pendingText = new Map<string, { sid: string; turnNum: number; text: string; reasoning: boolean }>();
  let flushHandle: number | ReturnType<typeof setTimeout> | null = null;
  let lastFlushAt = 0;
  //: Minimum gap between two text flushes. One flush per frame is still one
  //: full markdown+DOMPurify pass and one repaint of a growing multi-thousand-
  //: line bubble per frame; at ~8/s a 30 s answer repaints ~240 times instead of
  //: ~1800, which is what starved the main thread (menus and timers froze for
  //: tens of seconds while a 2000-line answer streamed).
  const FLUSH_MIN_INTERVAL_MS = 120;

  /** Apply every buffered text/reasoning fragment (idempotent, ordered). */
  const flushPendingText = () => {
    if (pendingText.size === 0) return;
    lastFlushAt = Date.now();
    const entries = [...pendingText.values()];
    pendingText.clear();
    for (const entry of entries) {
      if (entry.reasoning) {
        const target = sameTurnTailAi(entry.turnNum) ?? pushAiMessage(entry.sid, entry.turnNum);
        target.reasoning = (target.reasoning ?? '') + entry.text;
        target.streaming = true;
      } else {
        const tail = sameTurnTailAi(entry.turnNum);
        if (tail) {
          tail.content += entry.text;
          tail.streaming = true;
        } else {
          const created = pushAiMessage(entry.sid, entry.turnNum);
          created.content = entry.text;
          created.streaming = true;
        }
      }
      if (drafts.isDraftTurnActive(entry.turnNum)) {
        drafts.scheduleDraftWrite(entry.sid, entry.turnNum);
      }
    }
  };

  /**
   * Queue a fragment; a throttled flush carries everything buffered so far.
   * @param sid
   * @param turnNum
   * @param text
   * @param reasoning
   */
  const bufferText = (sid: string, turnNum: number, text: string, reasoning: boolean) => {
    const key = `${turnNum}\u0000${reasoning ? 'r' : 't'}`;
    const entry = pendingText.get(key);
    if (entry) {
      entry.text += text;
    } else {
      pendingText.set(key, { sid, turnNum, text, reasoning });
    }
    if (flushHandle !== null) return;
    const sinceLast = Date.now() - lastFlushAt;
    const delay = Math.max(0, FLUSH_MIN_INTERVAL_MS - sinceLast);
    if (delay === 0 && typeof requestAnimationFrame === 'function') {
      // Out of the throttle window: lead with a frame so a burst's head shows at once.
      flushHandle = requestAnimationFrame(() => {
        flushHandle = null;
        flushPendingText();
      });
      return;
    }
    // Inside the window (or no rAF): one trailing flush carries the rest. The
    // handle is never cancelled — a manual flush simply leaves this timer to
    // fire on an empty buffer, which is a no-op.
    flushHandle = setTimeout(
      () => {
        flushHandle = null;
        flushPendingText();
      },
      delay === 0 ? 16 : delay
    );
  };

  /**
   * Strategy registry for streamed chunk types (`CHUNK_HANDLERS[chunk.type]`).
   *
   * Each handler merges one streamed chunk into `chatMessages` (the single source
   * of truth) and persists the draft at the same cadence as the original branches:
   * text/reasoning share the buffered append path (flushed per frame and at every
   * terminal boundary), discrete tool stages flush first and then commit
   * immediately. The registry is exhaustive over `AgentChunkType`.
   */
  const CHUNK_HANDLERS: Record<AgentChunkType, (ctx: ChunkHandlerContext) => void> = {
    text: ({ sid, content, turnNum }) => {
      bufferText(sid, turnNum, content, false);
    },
    reasoning: ({ sid, content, turnNum }) => {
      // Model thinking block: appended into the `reasoning` field of the same-turn tail AI message,
      // without interfering with body text accumulation. Shares the buffered path; the
      // draft write it schedules keeps thinking content persisted with the stream.
      bufferText(sid, turnNum, content, true);
    },
    tool_start: ({ sid, content, turnNum, isActiveDraft, meta }) => {
      flushPendingText();
      chatMessages.value.push({
        session_id: sid,
        role: CHAT_ROLE.TOOL,
        content: '',
        toolName: content,
        toolStatus: 'running',
        toolId: meta?.tool_id,
        // Args are delivered with meta at tool_start time, so call arguments can be viewed while running
        toolArgs: meta?.args ?? undefined,
        id: allocateTempId(),
        turn_num: turnNum,
        timestamp: new Date().toISOString()
      });
      if (isActiveDraft) void drafts.commitDraftTurn(sid, turnNum);
    },
    tool_end: ({ sid, turnNum, isActiveDraft, meta }) => {
      const targetIdx = findToolRowIdx(turnNum, meta?.tool_id);
      if (targetIdx >= 0) {
        const row = chatMessages.value[targetIdx];
        if (row) {
          row.toolStatus = 'done';
          noteToolEnded(row);
        }
      }
      if (isActiveDraft) void drafts.commitDraftTurn(sid, turnNum);
    },
    tool_result: ({ sid, content, turnNum, isActiveDraft, meta }) => {
      // Fill the tool card this result belongs to with args and result text, and mark its status per `error`.
      // HITL resume special case: the interrupted tool card was created in the PREVIOUS (generate) turn,
      // while its tool_result arrives with the resume turn number (max+1) — the same-turn search misses it.
      // Fallback: the most recent TOOL card still 'running' (approve path) or 'failed' (reject path —
      // markRunningToolsFailed already ran before the resume frames arrive), so the execution result /
      // rejection notice lands on the card the user actually saw.
      let targetIdx = findToolRowIdx(turnNum, meta?.tool_id);
      if (targetIdx < 0) {
        for (let i = chatMessages.value.length - 1; i >= 0; i--) {
          const row = chatMessages.value[i];
          if (!row) continue;
          if (row.role === CHAT_ROLE.TOOL && (row.toolStatus === 'running' || row.toolStatus === 'failed')) {
            targetIdx = i;
            break;
          }
        }
      }
      const targetRow = targetIdx >= 0 ? chatMessages.value[targetIdx] : undefined;
      if (targetRow) {
        if (meta?.tool_name) targetRow.toolName = meta.tool_name;
        if (meta?.args) targetRow.toolArgs = meta.args;
        targetRow.toolResult = content;
        targetRow.toolStatus = meta?.error ? 'error' : 'done';
        // The backend's authoritative measurement (tool_end may never carry
        // one), plus the local end instant for the running ticker to freeze on.
        if (typeof meta?.duration_ms === 'number') {
          targetRow.toolDurationMs = meta.duration_ms;
        }
        noteToolEnded(targetRow);
      }
      // tool_result is a discrete stage: persist immediately (keep preceding content whether success or error)
      if (isActiveDraft) void drafts.commitDraftTurn(sid, turnNum);
    }
  };

  /**
   * Merge one streamed chunk into `chatMessages` by dispatching to `CHUNK_HANDLERS[type]`.
   *
   * This function is the shared message-rendering logic used by both `handleSend` (normal chat)
   * and the "HITL resume" path. The `turnNum` parameter bounds the scope, so unrelated history
   * messages are never mistaken for the target of the current streaming turn.
   *
   * @param sid Session id
   * @param content Chunk text (the body for text, the tool name for tool_start, the result text for tool_result)
   * @param type Semantic type
   * @param turnNum This turn's turn number (new messages are written into this turn)
   * @param meta Tool call metadata (only present for tool_result)
   */
  const appendStreamChunk = (
    sid: string,
    content: string,
    type: AgentChunkType,
    turnNum: number,
    meta?: StreamChunkMeta
  ) => {
    // Determine whether this belongs to an "active draft turn" (created on send, removed after onDone/error/stop).
    // On hit, write the draft in layers at the tail: text appends are debounced 200ms, discrete tool stages / first text are written immediately.
    const isActiveDraft = drafts.isDraftTurnActive(turnNum);
    CHUNK_HANDLERS[type]({ sid, content, turnNum, isActiveDraft, meta });
    // Trigger a reactive update
    chatMessages.value = [...chatMessages.value];
  };

  /**
   * Mark all tool cards still in `running` state as failed (UI turns to a red ✗).
   *
   * Used by every path where "a tool call did not finish normally": HITL reject, user abort, stream error.
   * In none of these scenarios does the backend send back the corresponding tool_end; an unmarked card would spin forever.
   */
  const markRunningToolsFailed = () => {
    let changed = false;
    chatMessages.value = chatMessages.value.map(m => {
      if (m.role === CHAT_ROLE.TOOL && m.toolStatus === 'running') {
        changed = true;
        return { ...m, toolStatus: 'failed' as const };
      }
      return m;
    });
    if (!changed) chatMessages.value = [...chatMessages.value];
  };

  /**
   * Clear the streaming marker on a turn's AI rows: the answer is final, so the
   * bubble renders it in full (the tail-only preview exists only to keep the
   * page alive while chunks arrive).
   * @param turnNum
   */
  const markStreamingFinished = (turnNum: number) => {
    for (const row of chatMessages.value) {
      if (row.turn_num === turnNum && row.role === CHAT_ROLE.AI && row.streaming) {
        row.streaming = false;
      }
    }
  };

  return { appendStreamChunk, markRunningToolsFailed, flushPendingText, markStreamingFinished };
}
