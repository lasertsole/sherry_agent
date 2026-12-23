/**
 * Post-interrupt delayed reconciliation slice.
 *
 * Backend only persists this round's messages when the agent graph completes,
 * so an interrupted round may still be generating. Wait 25 s, then pull history
 * (which deduplicates negative temp ids) and replace local rows with server
 * turn_num records.
 */
import { onUnmounted } from 'vue';
import type { Ref } from 'vue';
import type { LoadSessionHistory } from './use-session-lifecycle';

export interface PostInterruptReconcileDeps {
  sessionId: Ref<string>;
  isSending: Ref<boolean>;
  loadSessionHistory: LoadSessionHistory;
}

/** Explicit return surface of usePostInterruptReconcile(). */
type UsePostInterruptReconcileReturn = { schedule: (sid: string) => void };

/**
 * One-shot per burst: repeated interruptions reset the timer.
 * @param deps Shared session refs and history loader.
 * @param deps.sessionId
 * @param deps.isSending
 * @param deps.loadSessionHistory
 * @returns A scheduler for delayed post-interrupt history reconciliation.
 */
export function usePostInterruptReconcile({
  sessionId,
  isSending,
  loadSessionHistory
}: PostInterruptReconcileDeps): UsePostInterruptReconcileReturn {
  let timer: ReturnType<typeof setTimeout> | null = null;

  /**
   * Schedule the delayed history pull.
   * @param sid The session that was interrupted.
   * @returns Nothing; schedules the one-shot history pull.
   */
  const schedule = (sid: string) => {
    if (timer) clearTimeout(timer);
    timer = setTimeout(() => {
      timer = null;
      if (sessionId.value === sid && !isSending.value) {
        void loadSessionHistory(sid);
      }
    }, 25_000);
  };

  onUnmounted(() => {
    if (timer) {
      clearTimeout(timer);
      timer = null;
    }
  });

  return { schedule };
}
