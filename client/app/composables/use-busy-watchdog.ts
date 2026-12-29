/**
 * Busy-watchdog slice: asks the server whether a believed-active turn really
 * is still running, and settles stale busy state when it is not.
 */
import { onUnmounted } from 'vue';
import type { Ref } from 'vue';
// Explicit import (not an auto-import): the probe must be mockable from tests
// via vi.mock on a stable specifier.
// eslint-disable-next-line @typescript-eslint/no-restricted-imports
import { fetchTurnState } from '~/composables/bridge/session';
import { logUtil } from '~/utils/log';

export interface BusyWatchdogDeps {
  isSending: Ref<boolean>;
  mySid: string;
  /** Called when two consecutive probes report no active turn. */
  onIdle: (reason: string) => void;
}

/** How often the watchdog asks, and how long after a send the first check waits. */
const WATCHDOG_INTERVAL_MS = 5_000;
const WATCHDOG_GRACE_MS = 4_000;
/** A tick this much later than the interval means the page was not running. */
const WATCHDOG_STALLED_FACTOR = 2.5;

/** Explicit return surface of useBusyWatchdog(). */
type UseBusyWatchdogReturn = { start: () => void; stop: () => void; reconcileNow: (reason: string) => void };

export function useBusyWatchdog({ isSending, mySid, onIdle }: BusyWatchdogDeps): UseBusyWatchdogReturn {
  let watchdogTimer: ReturnType<typeof setInterval> | null = null;
  let extraProbeTimer: ReturnType<typeof setTimeout> | null = null;
  let busySince = 0;
  let idleReadings = 0;
  let lastWatchdogTickAt = 0;

  /** One probe: two consecutive idle answers settle the turn. */
  const probeTurnState = async () => {
    if (!isSending.value) return;
    try {
      const active = await fetchTurnState(mySid);
      idleReadings = active ? 0 : idleReadings + 1;
      if (idleReadings >= 2) onIdle('server reports no active turn');
    } catch {
      // A failed probe proves nothing; the next tick retries.
      idleReadings = 0;
    }
  };

  /**
   * Probe now and once more shortly after — the recovery path for a page that
   * just resumed (a frozen page can neither receive nor process the terminal
   * frame; what it needs is a fresh answer the moment it can run again).
   * @param reason Diagnostic label for the reconciliation trigger.
   */
  const reconcileNow = (reason: string) => {
    if (!isSending.value) return;
    logUtil.e(`[use-chat-stream] busy reconcile: ${reason}`);
    idleReadings = 0;
    void probeTurnState();
    if (extraProbeTimer !== null) clearTimeout(extraProbeTimer);
    extraProbeTimer = setTimeout(() => {
      extraProbeTimer = null;
      void probeTurnState();
    }, 1_200);
  };

  /**
   * While the composer believes it is streaming, ask the server whether the
   * turn is still running; two consecutive idle answers settle the state.
   */
  const start = () => {
    if (watchdogTimer !== null) return;
    busySince = Date.now();
    idleReadings = 0;
    lastWatchdogTickAt = Date.now();
    watchdogTimer = setInterval(() => {
      void (async () => {
        const now = Date.now();
        const gap = now - lastWatchdogTickAt;
        lastWatchdogTickAt = now;
        if (!isSending.value) {
          stop();
          return;
        }
        if (now - busySince < WATCHDOG_GRACE_MS) return;
        if (gap > WATCHDOG_INTERVAL_MS * WATCHDOG_STALLED_FACTOR) {
          reconcileNow(`watchdog gap ${Math.round(gap / 1000)}s`);
          return;
        }
        await probeTurnState();
      })();
    }, WATCHDOG_INTERVAL_MS);
  };

  /** Stop the watchdog (a settled turn no longer needs it). */
  const stop = () => {
    if (watchdogTimer !== null) clearInterval(watchdogTimer);
    watchdogTimer = null;
    if (extraProbeTimer !== null) clearTimeout(extraProbeTimer);
    extraProbeTimer = null;
    idleReadings = 0;
  };

  // Coming back into view / a socket reconnect are the natural "I can run
  // again" moments after a starved stretch; re-ask instead of waiting a tick.
  const onVisibilityChange = () => {
    if (typeof document !== 'undefined' && document.visibilityState === 'visible') {
      reconcileNow('page visible again');
    }
  };
  const onSocketConnected = () => reconcileNow('websocket (re)connected');
  if (typeof document !== 'undefined') {
    document.addEventListener('visibilitychange', onVisibilityChange);
  }
  on('ws:connected', onSocketConnected);

  onUnmounted(() => {
    stop();
    if (typeof document !== 'undefined') {
      document.removeEventListener('visibilitychange', onVisibilityChange);
    }
    off('ws:connected', onSocketConnected);
  });

  return { start, stop, reconcileNow };
}
