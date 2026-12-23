/**
 * Streaming chat slice for one session page: sending a message (streamed via
 * the unified bridge), stopping a generation, WS reconnect banner + queue
 * badge state and the post-interrupt delayed reconciliation.
 */
import { computed, onUnmounted, ref } from 'vue';
import type { Ref } from 'vue';
import type { Composer } from 'vue-i18n';
import { CHAT_ROLE } from '@/types/chat-role';
import type { MessageItem, HitlRequestData } from '../pages/home/type';
import type { MultiModalMessage } from '@/types/message';
import type { ChatController } from './messages';
import type { AgentChunkType, AgentSocket, QueuedAckInfo, QueuedInfo, TurnStartedInfo } from './bridge';
import type { StreamChunkMeta } from './use-stream-chunks';
import type { DraftPersistence } from './use-draft-persistence';
import type { ActiveTurnSnapshot } from './messages';
import type { LoadSessionHistory } from './use-session-lifecycle';
import { logUtil } from '~/utils/log';
// Explicit imports keep this orchestration module's dependencies visible to dpdm.
// eslint-disable-next-line @typescript-eslint/no-restricted-imports
import { useBusyWatchdog } from './use-busy-watchdog';
// eslint-disable-next-line @typescript-eslint/no-restricted-imports
import { useModelRetryStatus } from './use-model-retry-status';
// eslint-disable-next-line @typescript-eslint/no-restricted-imports
import { usePostInterruptReconcile } from './use-post-interrupt-reconcile';

/** One locally-registered send, keyed by its protocol `msg_id`. */
interface SendEntry {
  turnNum: number;
  userMsg: MessageItem;
  aiMsg: MessageItem;
}

/** One queued badge (a queued send awaiting its turn). */
export interface QueueBadge {
  msgId: string;
  position: number;
  queueSize: number;
  turn: number;
  /** The message text, so the queue list can show and edit it. */
  text: string;
}

/** Generate a protocol `msg_id` (RFC4122 v4 UUID, with a non-crypto fallback). */
export function generateMsgId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  return `msg-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

/** Collaborators of the chat stream slice. */
export interface ChatStreamDeps {
  /** The page's message list (single source of truth). */
  chatMessages: Ref<MessageItem[]>;
  /** Live session id of the page (route-derived). */
  sessionId: Ref<string>;
  /** This page instance's frozen session id (KeepAlive: one instance per sid). */
  mySid: string;
  /** Input box draft (two-way bound to the input component). */
  draft: Ref<string>;
  /** Whether the page is currently streaming a generation. */
  isSending: Ref<boolean>;
  /** The ongoing send-generation controller. */
  activeAgentController: Ref<ChatController | null>;
  /** The session's persistent agent socket (acquired once by the page). */
  socket: AgentSocket;
  /** Turn number currently receiving streamed chunks (send or HITL resume). */
  streamingTurn: Ref<number | null>;
  /** i18n translator. */
  t: Composer['t'];
  /** Snapshot the pending media base64 payloads (taken at send time). */
  getPendingMedia: () => { images: string[]; audios: string[]; videos: string[] };
  /** Clear the pending media selections (called after a send takes them). */
  clearMediaSelection: () => void;
  /** Rebuild the history list after the stream completes. */
  loadSessionHistory: LoadSessionHistory;
  /** Draft persistence slice. */
  drafts: Pick<
    DraftPersistence,
    | 'allocateTempId'
    | 'activeTurns'
    | 'trackDraftTurn'
    | 'writeDraftTurn'
    | 'commitDraftTurn'
    | 'untrackDraftTurn'
    | 'isDraftTurnActive'
  >;
  /** Streamed-chunk rendering slice. */
  chunks: {
    appendStreamChunk: (
      sid: string,
      content: string,
      type: AgentChunkType,
      turnNum: number,
      meta?: StreamChunkMeta
    ) => void;
    markRunningToolsFailed: () => void;
    /** Apply buffered streamed text now (called at every terminal boundary). */
    flushPendingText?: () => void;
    /** Clear the per-row streaming marker once a turn settles (full render). */
    markStreamingFinished?: (turnNum: number) => void;
  };
  /** HITL approval slice (approval requests surface through the pending card). */
  hitl: {
    handleHitlRequest: (data: HitlRequestData) => void;
    abortResume: () => void;
    clearRequest: () => void;
    /** Whether the given turn belongs to an in-flight HITL resume. */
    isResumeTurn: (turnNum: number | null) => boolean;
    /** The resume turn finished successfully (HITL slice owns its commit). */
    onTurnFinished: (turnNum: number) => void;
    /** The resume turn failed. */
    onTurnError: () => void;
  };
}

/** Explicit return surface of useChatStream(). */
type UseChatStreamReturn = {
  handleSend: (text: string) => Promise<void>;
  handleStop: () => void;
  handleContinueGeneration: (turnNum: number) => void;
  handleEdit: (turnNum: number, newText: string, rowId?: number) => void;
  handleSocketChunk: (content: string, type: AgentChunkType, _sessionId: string, meta?: StreamChunkMeta) => void;
  handleTurnStarted: (info: TurnStartedInfo) => void;
  handleQueued: (info: QueuedInfo) => void;
  handleSocketDone: (meta?: {
    modelName?: string;
    inputTokens?: number;
    outputTokens?: number;
    turnId?: string;
  }) => void;
  handleSocketError: (err: unknown) => void;
  reconnectState: Ref<
    { attempt: number; max: number } | null,
    { attempt: number; max: number } | { attempt: number; max: number } | null
  >;
  queueBadgeList: ComputedRef<QueueBadge[]>;
  cancelQueuedMessage: (msgId: string) => void;
  editQueuedMessage: (msgId: string, newText: string) => void;
  sendNow: (msgId: string) => void;
  handleQueuedCancelled: (info: QueuedAckInfo) => void;
  handleQueuedUpdated: (info: QueuedAckInfo) => void;
  handleSendNowAck: (info: QueuedAckInfo) => void;
  clearQueueBadge: () => void;
  onStreamReconnecting: (event: unknown) => void;
  onStreamReconnected: () => void;
  onStreamReconnectFailed: () => void;
  onStreamResumed: (event: unknown) => void;
  syncHistory: (sid?: string) => Promise<void>;
};

/**
 * Create the streaming chat slice for one session page.
 * @param deps
 */
export function useChatStream(deps: ChatStreamDeps): UseChatStreamReturn {
  const {
    chatMessages,
    sessionId,
    mySid,
    draft,
    isSending,
    activeAgentController,
    socket,
    streamingTurn,
    t,
    getPendingMedia,
    clearMediaSelection,
    loadSessionHistory,
    drafts,
    chunks,
    hitl
  } = deps;

  // Sibling slices own their own timers/listeners/teardown. The lambdas defer
  // references to helpers declared later in this composable.
  const watchdog = useBusyWatchdog({ isSending, mySid, onIdle: reason => settleStuckTurn(reason) });
  const retry = useModelRetryStatus({
    chatMessages,
    sessionId,
    streamingTurn,
    turnTailAi: turn => turnTailAi(turn)
  });
  const reconcile = usePostInterruptReconcile({ sessionId, isSending, loadSessionHistory });

  /**
   * WS stream reconnection status banner: null = not reconnecting; otherwise show 'Reconnecting (attempt/max times)'.
   * Data source is mitt events broadcast by bridge's sendChatMessageWs during exponential backoff reconnection
   * (stream:reconnecting / stream:reconnected / stream:reconnect:failed).
   */
  const reconnectState = ref<{ attempt: number; max: number } | null>(null);

  /**
   * Reconnection events only drive this session's banner (route may cache multiple session instances simultaneously)
   * @param event
   */
  // mitt Handler<unknown> requires the (event: unknown) signature; narrow the broadcast payload manually
  // (bridge.sendChatMessageWs emits { sessionId?, attempt?, maxAttempts? }).
  const onStreamReconnecting = (event: unknown) => {
    const payload = (typeof event === 'object' && event !== null ? event : {}) as {
      sessionId?: string;
      attempt?: number;
      maxAttempts?: number;
    };
    const current = sessionId.value || 'default';
    if (payload?.sessionId && payload.sessionId !== current) return;
    reconnectState.value = { attempt: payload?.attempt ?? 1, max: payload?.maxAttempts ?? 3 };
  };
  const onStreamReconnected = () => {
    reconnectState.value = null;
    // `stream_resume` is kept for older servers; one history request brings
    // both the missed messages and the running turn's snapshot (with its
    // turn_id watermark). Frames produced while that request is in flight are
    // held by the socket and flushed after the snapshot is applied.
    void syncHistory(mySid);
  };
  /** Server turn id -> this page's UI turn number (learned from turn_started/snapshot). */
  const turnIdToTurnNum = new Map<string, number>();

  /** The next free UI turn number (max existing + 1). */
  function nextTurnNum(): number {
    return chatMessages.value.reduce((max, m) => Math.max(max, m.turn_num), 0) + 1;
  }

  /**
   * Apply the authoritative snapshot of a running turn to its chat row.
   *
   * REPLACES the row's text — never appends. The turn's identity decides the
   * row: `turn_num` from the server, else the turn_id mapping learned from
   * `turn_started`, else the current streaming turn. A HITL resume re-uses the
   * original turn's row even though the server assigned a fresh turn id.
   * @param snapshot
   * @param options
   * @param options.startWatchdog
   */
  function applyActiveTurnSnapshot(snapshot: ActiveTurnSnapshot, options: { startWatchdog?: boolean } = {}): void {
    chunks.flushPendingText?.();
    const current = streamingTurn.value;
    const preferCurrent = current !== null && hitl.isResumeTurn(current);
    const mapped = snapshot.turn_id ? turnIdToTurnNum.get(snapshot.turn_id) : undefined;
    const turnNum = preferCurrent ? current : (snapshot.turn_num ?? mapped ?? current ?? nextTurnNum());
    if (snapshot.turn_id) turnIdToTurnNum.set(snapshot.turn_id, turnNum);

    let row = snapshot.turn_id
      ? chatMessages.value.find(r => r.role === CHAT_ROLE.AI && r.turn_id === snapshot.turn_id)
      : undefined;
    if (!row) row = turnTailAi(turnNum);
    if (row) {
      row.content = snapshot.text;
      if (snapshot.turn_id) row.turn_id = snapshot.turn_id;
      row.turn_num = turnNum;
    } else {
      chatMessages.value = [
        ...chatMessages.value,
        {
          session_id: mySid,
          role: CHAT_ROLE.AI,
          content: snapshot.text,
          reasoning: '',
          id: drafts.allocateTempId(),
          turn_num: turnNum,
          turn_id: snapshot.turn_id || undefined,
          timestamp: new Date().toISOString()
        }
      ];
    }
    chatMessages.value = [...chatMessages.value];
    streamingTurn.value = turnNum;
    isSending.value = true;
    socket.setSnapshotWatermark(snapshot.seq, snapshot.turn_id);
    if (options.startWatchdog !== false) watchdog.start();
  }

  /**
   * Fallback resume snapshot (the backend's ``stream_resume`` reply, kept for
   * older servers): apply it as a replacement value, never as a frame replay.
   * @param event
   */
  const onStreamResumed = (event: unknown) => {
    const payload = (typeof event === 'object' && event !== null ? event : {}) as {
      sessionId?: string;
      status?: string;
      text?: string;
      hasReasoning?: boolean;
      seq?: number;
      turnId?: string;
      turnNum?: number;
    };
    if (payload.sessionId && payload.sessionId !== mySid) return;
    if (payload.status === 'ok') {
      // The legacy reply path already has the send's watchdog running.
      applyActiveTurnSnapshot(
        {
          text: payload.text ?? '',
          has_reasoning: payload.hasReasoning === true,
          seq: payload.seq ?? 0,
          turn_id: payload.turnId ?? '',
          turn_num: payload.turnNum
        },
        { startWatchdog: false }
      );
      return;
    }
    if (payload.status !== 'gone') {
      void loadSessionHistory(mySid);
    }
  };
  const onStreamReconnectFailed = () => {
    reconnectState.value = null;
  };

  /** Locally-registered sends, keyed by protocol `msg_id` (for `turn_started` routing). */
  const sendByMsgId = new Map<string, SendEntry>();
  /** Most recently sent `msg_id` (fallback for `queued` frames without an id). */
  let lastSendMsgId: string | null = null;

  /**
   * Queue badges (one per queued send; a batch may enqueue several).
   * Data source is the backend `queued` frame for a send issued while the session
   * was still streaming (the message streams once earlier turns finish). Badges are
   * keyed by `msgId`, so `turn_started` can clear ALL badges of the turn's member
   * sends and a concurrent earlier stream can never wipe a newer badge.
   */
  const queueBadges = ref<QueueBadge[]>([]);

  /**
   * The queued messages as a list, in delivery order. The toolbar renders one
   * row per entry (position, editable text, send-now, cancel), which replaced
   * the single aggregate badge the batch drain needed.
   */
  const queueBadgeList = computed<QueueBadge[]>(() => [...queueBadges.value].sort((a, b) => a.position - b.position));

  /**
   * `queued` frame → queue badge. Only drives THIS instance's badge: matched against the frozen
   * `mySid`, not the live `sessionId` computed — the latter reads the globally shared route object
   * and flips to another sid while this KeepAlive-cached instance sits in the background.
   * @param info
   */
  const handleQueued = (info: QueuedInfo) => {
    if (info.sessionId !== mySid) return;
    const msgId = info.messageId ?? lastSendMsgId ?? '';
    const entry = msgId ? sendByMsgId.get(msgId) : undefined;
    const turn = entry?.turnNum ?? streamingTurn.value ?? 0;
    const text = entry?.userMsg.content ?? '';
    queueBadges.value = [
      ...queueBadges.value.filter(badge => badge.msgId !== msgId),
      { msgId, position: info.position, queueSize: info.queueSize, turn, text }
    ];
  };

  /**
   * Drop the badges belonging to the given turn (turn-scoped clear helper).
   * @param turnNum
   */
  const clearQueueBadgeForTurn = (turnNum: number | null) => {
    if (turnNum === null) return;
    queueBadges.value = queueBadges.value.filter(badge => badge.turn !== turnNum);
  };

  /**
   * Drop the badges of the given member `msg_id`s (turn_started consolidation).
   * @param msgIds
   */
  const clearQueueBadgesFor = (msgIds: string[]) => {
    const ids = new Set(msgIds);
    queueBadges.value = queueBadges.value.filter(badge => !ids.has(badge.msgId));
  };

  /** Drop every queue badge unconditionally (used when the stream/session is torn down). */
  const clearQueueBadge = () => {
    queueBadges.value = [];
  };

  /**
   * Queue row operations. Each is optimistic — the list updates now and the
   * backend's ack corrects it — because a queued row is a UI artifact until the
   * drain reaches it, and waiting a round trip to move a row would feel broken.
   * @param msgId
   */
  const cancelQueuedMessage = (msgId: string) => {
    socket.sendCancelQueued(msgId);
    queueBadges.value = queueBadges.value.filter(badge => badge.msgId !== msgId);
  };

  const editQueuedMessage = (msgId: string, newText: string) => {
    socket.sendEditQueued(msgId, newText);
    queueBadges.value = queueBadges.value.map(badge => (badge.msgId === msgId ? { ...badge, text: newText } : badge));
    const entry = sendByMsgId.get(msgId);
    if (entry) entry.userMsg.content = newText;
  };

  const sendNow = (msgId: string) => {
    socket.sendNow(msgId);
    // The message is about to be delivered (the turn it was waiting behind is
    // cancelled), so its row leaves the list now; `send_now_ack` puts it back if
    // the backend could not honour the move.
    queueBadges.value = queueBadges.value.filter(badge => badge.msgId !== msgId);
  };

  /**
   * `queued_cancelled` ack: a refused cancel means the row was already delivered.
   * @param info
   */
  const handleQueuedCancelled = (info: QueuedAckInfo) => {
    if (info.sessionId !== mySid) return;
    if (info.ok) {
      queueBadges.value = queueBadges.value.filter(badge => badge.msgId !== info.msgId);
    }
  };

  /**
   * `queued_updated` ack: only the failure case needs action (the row left QUEUED).
   * @param info
   */
  const handleQueuedUpdated = (info: QueuedAckInfo) => {
    if (info.sessionId !== mySid) return;
    if (!info.ok) {
      logUtil.w('[queue] edit refused; the message was already delivered', info.msgId);
    }
  };

  /**
   * `send_now_ack` ack: a refused move means the row is still queued, so keep its row.
   * @param info
   */
  const handleSendNowAck = (info: QueuedAckInfo) => {
    if (info.sessionId !== mySid) return;
    if (!info.ok) {
      logUtil.w('[queue] send-now refused; the message stays queued', info.msgId);
    }
  };

  /**
   * Session-level chunk handler: every `chunk` frame of this session is routed to
   * the turn currently receiving the reply (set by `handleSend` and updated by
   * `turn_started`). This is the handler the page installs once.
   *
   * This handler must NEVER touch the queue badges: `streamingTurn` points at the
   * turn that is streaming NOW, while a newer send of this session may already be
   * queued (badge visible) but not started; a chunk of the running turn must not
   * wipe that queued send's badge. Badge clearing is owned by `handleTurnStarted`
   * (all member badges of the starting batch) and by the done/error/stop paths.
   * @param content
   * @param type
   * @param _sessionId
   * @param meta
   */
  const handleSocketChunk = (content: string, type: AgentChunkType, _sessionId: string, meta?: StreamChunkMeta) => {
    // Route by the frame's own turn when known: a late chunk of the previous
    // turn must never land in the row of a turn that started meanwhile.
    const frameTurnId = meta?.turn_id ?? '';
    const mapped = frameTurnId ? turnIdToTurnNum.get(frameTurnId) : undefined;
    const turn = mapped ?? streamingTurn.value;
    if (turn === null) return;
    chunks.appendStreamChunk(mySid, content, type, turn, meta);
  };

  /**
   * `turn_started` handler: a generation turn began. The drain runs queued
   * messages ONE per turn, so the frame carries a single member in practice.
   *
   * Each member keeps its OWN turn number (assigned at send time as the next
   * turn after the running one, which the sequential drain preserves) — nothing
   * is merged onto another member's turn. Consolidating a multi-member frame
   * onto one turn was the batch-era contract; rewriting the numbers now would
   * desynchronise the per-turn row lookup the stream relies on.
   * @param info
   */
  const handleTurnStarted = (info: TurnStartedInfo) => {
    if (info.sessionId !== mySid) return;
    const members = info.messageIds
      .map(id => sendByMsgId.get(id))
      .filter((entry): entry is SendEntry => entry !== undefined)
      .sort((a, b) => a.turnNum - b.turnNum);
    if (members.length === 0) return;

    clearQueueBadgesFor(info.messageIds);
    // The turn now receiving frames is the LAST member's (the drain started it).
    const turnNum = members[members.length - 1]!.turnNum;
    streamingTurn.value = turnNum;
    if (info.turnId) {
      turnIdToTurnNum.set(info.turnId, turnNum);
      const ai = turnTailAi(turnNum);
      if (ai) ai.turn_id = info.turnId;
    }
    chatMessages.value = [...chatMessages.value];
  };

  /**
   * Drop the send registry entries of a finished turn.
   * @param turnNum
   */
  const dropSendEntries = (turnNum: number) => {
    for (const [msgId, entry] of sendByMsgId) {
      if (entry.turnNum === turnNum) sendByMsgId.delete(msgId);
    }
  };

  /**
   * The AI row that actually received this turn's streamed content: its LAST AI
   * row. The FIRST row of a turn can be an optimistic placeholder… matching it
   * would stamp the tokens onto a row the reply is not displayed in (live-verified
   * defect: the reply and its token meta ended up on two different rows once a
   * later turn's queued bubbles sat between them).
   * @param turnNum
   */
  const turnTailAi = (turnNum: number): MessageItem | undefined => {
    for (let i = chatMessages.value.length - 1; i >= 0; i--) {
      const row = chatMessages.value[i];
      if (row && row.role === CHAT_ROLE.AI && row.turn_num === turnNum) return row;
    }
    return undefined;
  };

  /**
   * Attach the model metadata carried by the done frame onto the turn's AI message.
   * @param turnNum
   * @param meta
   * @param meta.modelName
   * @param meta.inputTokens
   * @param meta.outputTokens
   */
  const attachDoneMeta = (
    turnNum: number,
    meta?: { modelName?: string; inputTokens?: number; outputTokens?: number }
  ) => {
    if (!meta) return;
    const ai = turnTailAi(turnNum);
    if (ai) {
      if (meta.modelName !== undefined) ai.modelName = meta.modelName;
      if (meta.inputTokens !== undefined) ai.inputTokens = meta.inputTokens;
      if (meta.outputTokens !== undefined) ai.outputTokens = meta.outputTokens;
      chatMessages.value = [...chatMessages.value];
    }
  };

  /**
   * Session-level `done` handler: the generation turn finished successfully.
   * Commits the turn's draft, untracks the batch members and reconciles history.
   * A HITL resume turn is completed by the HITL slice instead.
   * @param meta
   * @param meta.modelName
   * @param meta.inputTokens
   * @param meta.outputTokens
   * @param meta.turnId
   */
  const handleSocketDone = (meta?: {
    modelName?: string;
    inputTokens?: number;
    outputTokens?: number;
    turnId?: string;
  }) => {
    const mappedTurn = meta?.turnId ? turnIdToTurnNum.get(meta.turnId) : undefined;
    const turn = mappedTurn ?? streamingTurn.value;
    if (meta?.turnId) turnIdToTurnNum.delete(meta.turnId);
    if (turn === null) {
      // A terminal frame for a turn this page no longer tracks. While the page
      // still believes it is streaming, that belief is the stale one: the
      // server just proved the turn ended, so settle instead of leaving Stop
      // (and the queue placeholder) on for ever — the bug where a long answer
      // was cut at its output cap and the composer stayed "busy".
      if (isSending.value) {
        settleStuckTurn('done frame without a tracked turn');
        return;
      }
      // A SERVER-initiated turn just finished: the plan-continuation auto-turn,
      // a subagent-completion injection, a cron run. This page never sent it, so
      // it has no streaming turn to settle and no `turn_started` frame to adopt
      // (the auto-turn passes no turn identity) — but the answer IS persisted,
      // and without this refetch the continuation stayed invisible until a
      // manual reload. Reloading the newest turn page is the repair.
      void loadSessionHistory(mySid);
      return;
    }
    // A late done for a turn that is no longer the streaming one settles that
    // turn's bookkeeping without clearing the current turn.
    if (turn !== streamingTurn.value) {
      chunks.flushPendingText?.();
      chunks.markStreamingFinished?.(turn);
      attachDoneMeta(turn, meta);
      retry.settle(turn, 'succeeded');
      clearQueueBadgeForTurn(turn);
      void drafts
        .commitDraftTurn(mySid, turn)
        .then(() => drafts.untrackDraftTurn(mySid, turn))
        .catch(e => logUtil.e('[use-chat-stream] commitDraftTurn failed:', e))
        .finally(() => dropSendEntries(turn));
      return;
    }

    // The graph stopped streaming, so every tool card still spinning never got
    // its result: close them out (the same marking the abort/error paths use).
    // A paused-for-approval turn sends `hitl_request` INSTEAD of `done`, so its
    // card keeps spinning while the human decides, as intended.
    chunks.flushPendingText?.();
    chunks.markStreamingFinished?.(turn);
    chunks.markRunningToolsFailed();
    if (hitl.isResumeTurn(turn)) {
      hitl.onTurnFinished(turn);
      streamingTurn.value = null;
      return;
    }
    attachDoneMeta(turn, meta);
    retry.settle(turn, 'succeeded');
    clearQueueBadgeForTurn(turn);
    // Release the composer SYNCHRONOUSLY: the busy state must not depend on the
    // draft write, whose failure would otherwise leave the stop button on.
    activeAgentController.value = null;
    isSending.value = false;
    streamingTurn.value = null;
    void drafts
      .commitDraftTurn(mySid, turn)
      .then(() => drafts.untrackDraftTurn(mySid, turn))
      .catch(e => logUtil.e('[use-chat-stream] commitDraftTurn failed:', e))
      .finally(() => {
        dropSendEntries(turn);
        void loadSessionHistory(mySid);
      });
  };

  /**
   * Reconcile a client that believes it is streaming while the server is done.
   *
   * Called when a terminal frame arrives without a tracked turn, and by the
   * watchdog below when the terminal frame never arrived at all. Refreshing the
   * history is what actually repairs the bubble: the server persisted the
   * answer, its token line and the final tool states.
   * @param reason
   */
  const settleStuckTurn = (reason: string) => {
    logUtil.e(`[use-chat-stream] settling a stale busy state: ${reason}`);
    chunks.flushPendingText?.();
    if (streamingTurn.value !== null) chunks.markStreamingFinished?.(streamingTurn.value);
    chunks.markRunningToolsFailed();
    activeAgentController.value = null;
    isSending.value = false;
    streamingTurn.value = null;
    watchdog.stop();
    void loadSessionHistory(mySid);
  };

  /**
   * `ws:resumable`: the turn that just ended (Stop or heartbeat timeout) left a
   * pure-text answer the backend can continue. Marks the tail AI row of the
   * streaming turn so its Continue generation button appears.
   *
   * The terminal frame is emitted BEFORE the page's done/stopped handling, so
   * `streamingTurn` still names the row. A flag for another session (another
   * KeepAlive-cached page) is ignored.
   * @param event Raw mitt payload.
   */
  const onResumable = (event: unknown) => {
    const payload = (typeof event === 'object' && event !== null ? event : {}) as { sessionId?: string };
    if (payload.sessionId && payload.sessionId !== mySid) return;
    // The user's own Stop clears `streamingTurn` immediately (the button flips
    // back before any frame arrives), so a stopped frame usually lands with no
    // streaming turn: fall back to the transcript's tail row, which is the
    // answer that was just cut off.
    const turn = streamingTurn.value ?? chatMessages.value.reduce((max, row) => Math.max(max, row.turn_num), 0);
    const aiMsg = turnTailAi(turn);
    if (!aiMsg) return;
    aiMsg.resumable = true;
    chatMessages.value = [...chatMessages.value];
  };
  on('ws:resumable', onResumable);

  /**
   * `ws:continue_ack`: the backend accepted or refused a continue request.
   *
   * A refusal happens BEFORE any stream starts, so the page is still in its
   * optimistic busy state: settle it, hide the button and tell the user why. A
   * success needs no action — the continuation's chunks follow.
   * @param event Raw mitt payload.
   */
  const onContinueAck = (event: unknown) => {
    const payload = (typeof event === 'object' && event !== null ? event : {}) as {
      sessionId?: string;
      ok?: boolean;
      reason?: string | null;
    };
    if (payload.sessionId && payload.sessionId !== mySid) return;
    if (payload.ok === true) return;
    settleNoActiveTurn();
    const turn = chatMessages.value.reduce((max, row) => Math.max(max, row.turn_num), 0);
    const aiMsg = turnTailAi(turn);
    if (aiMsg) {
      aiMsg.resumable = false;
      chatMessages.value = [...chatMessages.value];
    }
    if (payload.reason === 'busy') {
      toastWarn(t('errors.continueBusy'));
    } else {
      toastWarn(t('errors.breakpointStale'));
    }
    void loadSessionHistory(mySid);
  };
  on('ws:continue_ack', onContinueAck);

  /**
   * `ws:edit_ack`: the backend refused a message edit, or accepted it while
   * SKIPPING the workspace rollback. A refusal means the page already truncated
   * its rows and appended the optimistic pair, so the repair is a history reload
   * (the server's rows are authoritative); the toast names the reason. A skipped
   * rollback is a warning only: the re-run's frames still follow.
   * @param event Raw mitt payload.
   */
  const onEditAck = (event: unknown) => {
    const payload = (typeof event === 'object' && event !== null ? event : {}) as {
      sessionId?: string;
      ok?: boolean;
      reason?: string | null;
      rollbackSkipped?: boolean;
    };
    if (payload.sessionId && payload.sessionId !== mySid) return;
    if (payload.ok === true) {
      if (payload.rollbackSkipped === true) toastWarn(t('errors.editRollbackSkipped'));
      return;
    }
    settleNoActiveTurn();
    if (payload.reason === 'busy') {
      toastWarn(t('errors.editBusy'));
    } else if (payload.reason === 'not_latest') {
      toastWarn(t('errors.editNotLatest'));
    } else if (payload.reason === 'compacted' || payload.reason === 'not_found') {
      toastWarn(t('errors.editCompacted'));
    } else {
      toastError(t('errors.replyFailed', { reason: payload.reason || 'edit_failed' }));
    }
    void loadSessionHistory(mySid);
  };
  on('ws:edit_ack', onEditAck);

  /**
   * Continue the interrupted answer shown in row `turnNum`.
   *
   * The continuation appends to the SAME row (the backend writes a second
   * message; the UI merges them until the history reload separates them). The
   * row's `[interrupted]` marker prefix is stripped locally so the merged text
   * reads as one answer.
   * @param turnNum The interrupted AI row's turn number.
   */
  const handleContinueGeneration = (turnNum: number) => {
    if (isSending.value) return;
    const aiMsg = turnTailAi(turnNum);
    if (!aiMsg) return;
    aiMsg.resumable = false;
    aiMsg.content = aiMsg.content.replace(/^\[interrupted(?::[a-z_]+)?\]\s*/i, '');
    chatMessages.value = [...chatMessages.value];

    isSending.value = true;
    streamingTurn.value = turnNum;
    watchdog.start();
    socket.sendContinueGeneration();
  };

  /**
   * Rewrite a sent user message and re-run it.
   *
   * Mirrors `handleSend` except that it TRUNCATES first and keeps the edited
   * turn's number: every row at or after that turn is optimistic-only once the
   * server drops it, so they leave the list, and the fresh user/AI pair takes
   * the edited turn's place. The backend re-runs the text through the ordinary
   * queue path with a fresh `msg_id`, so the normal turn frames follow.
   * @param turnNum The edited turn's number.
   * @param newText The replacement text.
   * @param rowId The persisted row id of the edited message (0/negative when unknown).
   */
  const handleEdit = (turnNum: number, newText: string, rowId?: number) => {
    if (isSending.value) return;
    const sid = sessionId.value || 'default';
    chatMessages.value = chatMessages.value.filter(row => row.turn_num < turnNum);
    // The server deletes those turns; drop their cached copies as well, or the
    // next history load's merge re-adds rows the backend no longer has.
    void clearCachedMessagesFromTurn(sid, turnNum);

    const userMsg: MessageItem = {
      session_id: sid,
      role: CHAT_ROLE.USER,
      content: newText,
      id: drafts.allocateTempId(),
      turn_num: turnNum,
      timestamp: new Date().toISOString()
    };
    const aiMsg: MessageItem = {
      session_id: sid,
      role: CHAT_ROLE.AI,
      content: '',
      reasoning: '',
      id: drafts.allocateTempId(),
      turn_num: turnNum,
      timestamp: new Date().toISOString()
    };
    chatMessages.value = [...chatMessages.value, userMsg, aiMsg];

    isSending.value = true;
    streamingTurn.value = turnNum;
    watchdog.start();
    drafts.trackDraftTurn(sid, turnNum);

    const msgId = generateMsgId();
    lastSendMsgId = msgId;
    sendByMsgId.set(msgId, { turnNum, userMsg, aiMsg });
    socket.sendEditMessage(turnNum, newText, msgId, rowId);
  };

  /**
   * Session-level error handler: mark running tools failed and surface the failure
   * on the turn's AI bubble.
   * @param err
   */
  const handleSocketError = (err: unknown) => {
    chunks.flushPendingText?.();
    const turn = streamingTurn.value;
    if (turn !== null) chunks.markStreamingFinished?.(turn);
    activeAgentController.value = null;
    clearQueueBadgeForTurn(turn);
    const aiMsg = turn === null ? undefined : turnTailAi(turn);
    const isResume = hitl.isResumeTurn(turn);
    retry.settle(turn, 'exhausted');
    if (err instanceof StreamInterruptedError) {
      // Network stream loss (final failure after the reconnect budget is exhausted): content may have partially rendered,
      // so never overwrite existing body text with the failure message; only show the interruption hint when the AI body is empty.
      // Draft kept + one-shot reconciliation of the server-persisted result 25s later (the server may still be generating).
      if (aiMsg && !aiMsg.content) {
        aiMsg.content = t('errors.streamInterrupted');
        chatMessages.value = [...chatMessages.value];
      }
      chunks.markRunningToolsFailed();
      if (turn !== null) void drafts.writeDraftTurn(mySid, turn);
      if (isResume) hitl.onTurnError();
      else reconcile.schedule(mySid);
      isSending.value = false;
      streamingTurn.value = null;
      watchdog.stop();
      return;
    }
    if (aiMsg) {
      aiMsg.content = t('errors.replyFailed', { reason: String(err) });
      chatMessages.value = [...chatMessages.value];
    }
    chunks.markRunningToolsFailed();
    // Persist a draft snapshot that includes the failed state
    if (turn !== null) {
      void drafts.writeDraftTurn(mySid, turn);
      dropSendEntries(turn);
    }
    if (isResume) hitl.onTurnError();
    isSending.value = false;
    streamingTurn.value = null;
    watchdog.stop();
  };

  // Timers/listeners for the watchdog, retry and post-interrupt slices are
  // torn down by those composables; only the stream-owned events remain here.
  onUnmounted(() => {
    off('ws:resumable', onResumable);
    off('ws:continue_ack', onContinueAck);
    off('ws:edit_ack', onEditAck);
  });

  /** Clear the busy state when a reconnect snapshot proves the turn ended. */
  const settleNoActiveTurn = () => {
    chunks.flushPendingText?.();
    if (streamingTurn.value !== null) chunks.markStreamingFinished?.(streamingTurn.value);
    chunks.markRunningToolsFailed();
    activeAgentController.value = null;
    isSending.value = false;
    streamingTurn.value = null;
    watchdog.stop();
  };

  /**
   * One round trip for a (re)connect: persisted history + the active turn's
   * snapshot. Frames arriving meanwhile are held by the socket and flushed only
   * after the snapshot's text/watermark are applied, so no stale delta can land
   * ahead of the authoritative text. The request is bounded at 10 s; a timed-out
   * response may still cache rows but is gated out of the chat list.
   * @param sid
   */
  let snapshotSyncInFlight = false;

  async function syncHistory(sid: string = mySid): Promise<void> {
    if (snapshotSyncInFlight) return;
    snapshotSyncInFlight = true;
    socket.holdFrames();
    let apply = true;
    let timer: ReturnType<typeof setTimeout> | null = null;
    let active: ActiveTurnSnapshot | null;
    let released = false;
    const release = () => {
      if (released) return;
      released = true;
      socket.releaseFrames();
    };
    try {
      try {
        active = await Promise.race([
          loadSessionHistory(sid, { includeActiveTurn: true, shouldApply: () => apply }),
          new Promise<null>(resolve => {
            timer = setTimeout(() => {
              apply = false;
              resolve(null);
            }, 10_000);
          })
        ]);
      } catch (e) {
        logUtil.e('[use-chat-stream] history snapshot failed:', e);
        active = null;
      } finally {
        if (timer !== null) clearTimeout(timer);
      }

      const turnBefore = streamingTurn.value;
      if (active) {
        applyActiveTurnSnapshot(active);
        release();
        return;
      }

      socket.setSnapshotWatermark(0, '');
      release();
      // No running turn. A held `done` may have settled the send already; only
      // when nothing did, clear the stale busy state. A held `turn_started` for
      // a NEW turn changes streamingTurn, so it must not be settled.
      if (
        isSending.value &&
        socket.hasPendingMidStreamSends() &&
        (streamingTurn.value === turnBefore || streamingTurn.value === null)
      ) {
        // Only a mid-stream turn can have ended while disconnected; a pre-chunk
        // send is resumable and must stay pending until its turn starts. Keep
        // the composer busy while such a send remains — clearing it here would
        // show idle just before the resent turn starts streaming.
        socket.settlePendingMidStreamSends();
        if (!socket.hasPendingSends()) settleNoActiveTurn();
      }
    } finally {
      release();
      snapshotSyncInFlight = false;
    }
  }

  /**
   * Handle input box send: add the user message to the list, and obtain the AI reply via a streaming request (Tauri IPC or browser WebSocket).
   *
   * Streamed replies are dynamically segmented: the backend distinguishes conversation text from tool calls by chunk type
   * (text / tool_start / tool_end); the frontend accordingly creates/updates separate message bubbles in real time —
   * one bubble for the conversation, one bubble per tool call.
   *
   * @param text User input content
   */
  const handleSend = async (text: string) => {
    // 200K MAX_TOKEN guard: warn (non-blocking) when the backend config is
    // invalid; the warning stays silent when valid or when the fetch fails.
    try {
      const cfg = await getModelConfigCached();
      if (!cfg.valid) {
        toastWarn(t('chat.tokenGuard.title'), t('chat.tokenGuard.detail'), 6000);
      }
    } catch (e) {
      logUtil.e('[use-chat-stream] token guard config fetch failed:', e);
      // Config fetch failure (backend down, etc.) — never block sending.
    }

    const sid = sessionId.value || 'default';

    // Compute the next turn number: current max turn_num + 1, not the array length.
    const turnNum = chatMessages.value.reduce((max, m) => Math.max(max, m.turn_num), 0) + 1;

    // Carry the images/audios/videos pending send (taken from the pending lists at send time)
    const pendingMedia = getPendingMedia();
    const imageBase64List = pendingMedia.images;
    const audioBytesList = pendingMedia.audios;
    const videoBytesList = pendingMedia.videos;

    // Append the user message (displayed locally immediately)
    const userMsg: MessageItem = {
      session_id: sid,
      role: CHAT_ROLE.USER,
      content: text,
      images: imageBase64List,
      audios: audioBytesList,
      videos: videoBytesList,
      id: drafts.allocateTempId(),
      turn_num: turnNum,
      timestamp: new Date().toISOString()
    };

    // Initial AI placeholder message (content filled progressively by streamed chunks)
    const aiMsg: MessageItem = {
      session_id: sid,
      role: CHAT_ROLE.AI,
      content: '',
      reasoning: '',
      id: drafts.allocateTempId(),
      turn_num: turnNum,
      timestamp: new Date().toISOString()
    };

    chatMessages.value = [...chatMessages.value, userMsg, aiMsg];

    // After sending, clear the pending images/audios/videos and the input area
    clearMediaSelection();
    draft.value = '';

    // Capture the busy flag BEFORE flipping `isSending`: a send issued while the
    // session is already streaming is QUEUED (the backend confirms with a `queued`
    // frame) and does NOT start a turn now. Overwriting `streamingTurn` with the
    // queued turn would misroute the running turn's remaining chunks AND make the
    // running turn's chunks clear the queued send's badge. Only an idle send starts
    // a turn immediately; `turn_started` moves `streamingTurn` to the batch's
    // trailing turn once the queued batch actually starts.
    const wasSending = isSending.value;
    isSending.value = true;
    if (!wasSending) streamingTurn.value = turnNum;
    // Safety net for a terminal frame that never reaches this page.
    watchdog.start();

    // Register this turn as an "active draft turn" so appendStreamChunk can persist accordingly;
    // the first registration immediately writes a "cache-on-send" frame (user message + empty AI placeholder).
    // Removed when the stream completes normally (onDone); kept on error/abort/reject so the draft caches the failed-stage content.
    drafts.trackDraftTurn(sid, turnNum);

    // Frozen protocol: every send carries a client-generated `msg_id`; record it so
    // `turn_started.message_ids` / `queued.message_id` map back to this local turn.
    const msgId = generateMsgId();
    lastSendMsgId = msgId;
    sendByMsgId.set(msgId, { turnNum, userMsg, aiMsg });

    try {
      const req: MultiModalMessage = { text };
      if (imageBase64List.length > 0) req.image_base64_list = imageBase64List;
      if (audioBytesList.length > 0) req.audio_bytes_list = audioBytesList;
      if (videoBytesList.length > 0) req.video_bytes_list = videoBytesList;
      activeAgentController.value = postAgentStream(
        sid,
        req,
        handleSocketChunk,
        handleSocketDone,
        handleSocketError,
        hitl.handleHitlRequest,
        handleQueued,
        msgId
      );
    } catch (e) {
      // Synchronous throw (rare); the stream never started, so just unlock directly.
      // Draft kept here as well: user message + empty AI placeholder + failure message are all cached.
      activeAgentController.value = null;
      sendByMsgId.delete(msgId);
      aiMsg.content = t('errors.sendFailed', { reason: String(e) });
      chatMessages.value = [...chatMessages.value];
      void drafts.writeDraftTurn(sid, turnNum);
      streamingTurn.value = null;
      isSending.value = false;
    }
  };

  /** Stop the current AI reply generation: send `{type:'stop'}` on the SAME socket (never close it). */
  const handleStop = () => {
    // Session-level stop: one frame halts the session's generation, and every
    // in-flight send of this session settles as aborted on the shared socket.
    chunks.flushPendingText?.();
    if (streamingTurn.value !== null) chunks.markStreamingFinished?.(streamingTurn.value);
    void socket.stop();
    activeAgentController.value = null;
    // If a HITL resume stream recovery is in flight, abort that controller as well
    // (its abort sends {type:'stop'} to the backend, making answering=False and triggering a CancelledError)
    hitl.abortResume();
    // The aborted turn did not finish; mark the still-running tool cards as failed (red ✗)
    chunks.markRunningToolsFailed();
    // Aborting also counts as an "unfinished turn": for every active draft turn of this session, write a snapshot
    // that includes the failed state, so that after stopping, a refresh still shows the produced
    // greeting/analysis/preliminary tool stages instead of the whole turn disappearing.
    const sid = sessionId.value || 'default';
    for (const turnNum of drafts.activeTurns()) {
      void drafts.writeDraftTurn(sid, turnNum);
    }
    // After aborting, the pending-approval card has already been handled by this approval flow; no need to show it again
    hitl.clearRequest();
    // Every queued badge belongs to the aborted sends: drop them so they cannot linger
    clearQueueBadge();
    streamingTurn.value = null;
    isSending.value = false;
    watchdog.stop();
  };

  return {
    handleSend,
    handleStop,
    handleContinueGeneration,
    handleEdit,
    handleSocketChunk,
    handleTurnStarted,
    handleQueued,
    handleSocketDone,
    handleSocketError,
    reconnectState,
    queueBadgeList,
    cancelQueuedMessage,
    editQueuedMessage,
    sendNow,
    handleQueuedCancelled,
    handleQueuedUpdated,
    handleSendNowAck,
    clearQueueBadge,
    onStreamReconnecting,
    onStreamReconnected,
    onStreamReconnectFailed,
    onStreamResumed,
    syncHistory
  };
}
