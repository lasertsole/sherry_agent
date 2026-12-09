/** Session record */
export interface SessionRecord {
  /** Title */
  title: string;
  /** True creation time (first message of the session) */
  createTime: string;
  /** Last activity time (newest message); kept separate from createTime so
   *  subsequent turns never rewrite the displayed creation time. */
  lastTime?: string;
  /** id */
  id: string;
  /** Messages */
  messages?: MessageItem[];
  /** Whether the user has renamed it via editing: after editing, the title no longer follows the
   *  last user message and is displayed in a highlight color */
  renamed?: boolean;
  /** The session this one was branched from (a side chat or a turn fork). */
  parentSessionId?: string;
  /** The parent's display title at list time (falls back to its id in the tooltip). */
  parentTitle?: string;
  /** The parent turn a branch was forked at (absent for a quote side chat). */
  forkTurnNum?: number;
  /** Session kind (S5). Absent = ordinary chat. */
  type?: 'chat' | 'team' | 'meeting';
  /** Team display name when `type === 'team'` (inferred from metadata when the backend has no field). */
  teamName?: string;
  /** Meeting topic / id when `type === 'meeting'`. */
  meetingTopic?: string;
  meetingId?: string;
  /** Bound project directory from `GET /sessions`; empty when unbound.
   *  The sidebar groups rows by this value (leaf directory name as the label). */
  projectDir?: string;
}

/** Toolbar tool */
export interface Tool {
  /** Tool name */
  toolName: string;
  /** Icon */
  icon: string;
  /** Hover tooltip (media entries carry none: the trigger names the category) */
  title?: string;
  /** Event to trigger */
  event: string;
  /** label--for component adaptation */
  label?: string;
}

/** Message */
export interface MessageItem {
  /** Session id */
  session_id: string;
  /** Role */
  role: CHAT_ROLE;
  /** Content */
  content: string;
  /** Images carried by the message.
   *  User message: raw base64 (without the data: prefix; must be rendered locally with a data:image/*;base64, prefix);
   *  AI message: persisted absolute file path (e.g. C:/.../src/<session_id>/media/<ts>.png,
   *  which must go through the backend /media?session_id=<sid>&filename=<basename> to become a renderable URL)
   *  or a content-addressed `sherry-artifact://<sid>/<name>` reference, served through /artifacts. */
  images?: string[];
  /** Audios carried by the message.
   *  User message: raw base64 (without the data: prefix; must be rendered locally with a data:audio/*;base64, prefix);
   *  AI message: persisted absolute file path (e.g. C:/.../src/<session_id>/media/<ts>.mp3,
   *  which must go through the backend /media?session_id=<sid>&filename=<basename> to become a renderable URL). */
  audios?: string[];
  /** Videos carried by the message.
   *  User message: raw base64 (without the data: prefix; must be rendered locally with a data:video/*;base64, prefix);
   *  AI message: persisted absolute file path (e.g. C:/.../src/<session_id>/media/<ts>.mp4,
   *  which must go through the backend /media?session_id=<sid>&filename=<basename> to become a renderable URL). */
  videos?: string[];
  /** Message id */
  id: number;
  /** Conversation turn number */
  turn_num: number;
  /** Server turn identity while this row is the live streaming row (never on history rows). */
  turn_id?: string;
  /** Timestamp */
  timestamp: string;
  /** Tool name (only set when role=TOOL; identifies which tool call) */
  toolName?: string;
  /**
   * Backend tool-call id (only set when role=TOOL and the frame carried
   * `meta.tool_id`). This is the row's identity for pairing: one assistant
   * message may declare N tool calls, so the backend emits all N `tool_start`
   * frames first and only then their `tool_end`/`tool_result` frames — position
   * alone cannot tell them apart. Never set on history rows (the history API
   * does not expose it), so every lookup must tolerate its absence.
   */
  toolId?: string;
  /** Tool execution duration in ms (only set when role=TOOL; measured by the backend, monotonic) */
  toolDurationMs?: number;
  /** Earliest completion instant, epoch ms — freezes the running ticker (never on history rows) */
  toolEndedAtMs?: number;
  /** Tool status: running=calling, done=completed, failed=rejected/failed, error=execution error (only set when role=TOOL) */
  toolStatus?: 'running' | 'done' | 'failed' | 'error';
  /**
   * Whether an AI row declares tool calls (history rows only). The fold
   * classifier treats such a row as unfinished work, never as the final answer:
   * its tool results may be missing or still running.
   */
  hasToolCalls?: boolean;
  /** Tool call arguments (only set when role=TOOL and a tool_result has been received) */
  toolArgs?: Record<string, unknown>;
  /** Tool execution result text (only set when role=TOOL and a tool_result has been received) */
  toolResult?: string;
  /** Model thinking/reasoning process (only set for role=AI; appended chunk by chunk when streaming, written in full at once when backfilling history) */
  reasoning?: string | null;
  /**
   * Still being streamed (only true for the live AI row of a running turn; never
   * set on history rows). The bubble uses it to render only the TAIL of a very
   * long answer while it streams — one enormous row starves the page — and the
   * full text once the turn settles.
   */
  streaming?: boolean;
  /** Model name (only set for role=AI; from the backend done frame / history row's model_name) */
  modelName?: string;
  /** Input token count (only set for role=AI; from the backend done frame / history row's input_tokens) */
  inputTokens?: number;
  /** Output token count (only set for role=AI; from the backend done frame / history row's output_tokens) */
  outputTokens?: number;
  /**
   * Origin marker (only on history rows whose backend origin is non-null; see
   * `CachedMessage.origin` in `composables/db.ts`). `"subagent_completion"` marks a
   * background-task completion carrier: a USER-role row that ChatBox renders as a centered,
   * muted system card instead of the regular user bubble. Legacy rows (no origin) keep the
   * existing user-bubble rendering.
   */
  origin?: string;
  /**
   * Whether this AI row is the tail of an interrupted PURE-TEXT answer the
   * backend can continue (`stopped`/`done` frame flag). In-memory only: a
   * history reload re-derives it from the `[interrupted]` marker content.
   */
  resumable?: boolean;
  /**
   * Live model-retry progress for this AI turn (from the `model_retry` WS frame).
   * Never persisted: it decorates the in-memory streaming row, so a history reload
   * simply drops it.
   */
  retryStatus?: {
    status: 'scheduled' | 'succeeded' | 'exhausted';
    /** Physical attempt number represented by this frame (includes extras). */
    attempt: number;
    /** Attempts that consumed the ordinary retry budget. */
    budgetAttempt?: number;
    maxAttempts: number;
    /** How many retries had completed when this frame was emitted. */
    retries: number;
    /** Auth-refresh / signature-repair attempts (they do not consume budget). */
    extraAttempts?: number;
    /** Fallback switches already made this turn. */
    fallbackSwitches?: number;
    reason?: string;
    delayMs?: number;
  };
}

/** Role */
import { CHAT_ROLE } from '@/types/chat-role';

export { CHAT_ROLE };

/** HITL approval request (corresponds to the backend HitlInterruptData) */
export interface HitlRequestData {
  tool_name: string;
  tool_args: Record<string, unknown>;
  description: string;
  allowed_decisions: string[];
}
