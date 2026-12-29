/**
 * Model-call retry progress slice (the `model_retry` push).
 *
 * Decorates the live AI row so the turn shows "retrying 2/11" while the
 * provider backs off; the history row is updated in place, never duplicated.
 */
import { onUnmounted } from 'vue';
import type { Ref } from 'vue';
import type { MessageItem } from '../pages/home/type';

export interface ModelRetryDeps {
  chatMessages: Ref<MessageItem[]>;
  sessionId: Ref<string>;
  streamingTurn: Ref<number | null>;
  turnTailAi: (turnNum: number) => MessageItem | undefined;
}

/** Explicit return surface of useModelRetryStatus(). */
type UseModelRetryStatusReturn = {
  onModelRetry: (event: unknown) => void;
  settle: (turn: number | null, status: 'succeeded' | 'exhausted') => void;
};

export function useModelRetryStatus({
  chatMessages,
  sessionId,
  streamingTurn,
  turnTailAi
}: ModelRetryDeps): UseModelRetryStatusReturn {
  /**
   * `ws:model_retry` handler.
   * @param event Raw mitt payload.
   */
  const onModelRetry = (event: unknown) => {
    const data = (typeof event === 'object' && event !== null ? event : {}) as {
      session_id?: string;
      content?: {
        status?: string;
        attempt?: number;
        budget_attempt?: number;
        max_attempts?: number;
        retries?: number;
        extra_attempts?: number;
        fallback_switches?: number;
        reason?: string;
        delay_ms?: number;
      };
    };
    if (data.session_id && data.session_id !== (sessionId.value || 'default')) return;
    const content = data.content;
    if (!content || !['scheduled', 'succeeded', 'exhausted'].includes(String(content.status))) return;
    const turn = streamingTurn.value;
    const aiMsg = turn !== null ? turnTailAi(turn) : undefined;
    if (!aiMsg) return;
    aiMsg.retryStatus = {
      status: content.status as 'scheduled' | 'succeeded' | 'exhausted',
      attempt: Number(content.attempt ?? 1),
      budgetAttempt: Number(content.budget_attempt ?? content.attempt ?? 1),
      maxAttempts: Number(content.max_attempts ?? 1),
      retries: Number(content.retries ?? 0),
      extraAttempts: Number(content.extra_attempts ?? 0),
      fallbackSwitches: Number(content.fallback_switches ?? 0),
      reason: content.reason ? String(content.reason) : undefined,
      delayMs: Number(content.delay_ms ?? 0)
    };
    chatMessages.value = [...chatMessages.value];
  };

  /**
   * Mark the live AI row's retry indicator as settled when no explicit event arrived.
   * @param turn
   * @param status
   */
  const settle = (turn: number | null, status: 'succeeded' | 'exhausted') => {
    if (turn === null) return;
    const aiMsg = turnTailAi(turn);
    if (!aiMsg?.retryStatus || aiMsg.retryStatus.status !== 'scheduled') return;
    aiMsg.retryStatus = { ...aiMsg.retryStatus, status };
    chatMessages.value = [...chatMessages.value];
  };

  on('ws:model_retry', onModelRetry);
  onUnmounted(() => off('ws:model_retry', onModelRetry));

  return { onModelRetry, settle };
}
