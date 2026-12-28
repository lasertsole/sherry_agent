import { logUtil } from '~/utils/log';
import { defineStore } from 'pinia';
import { computed, ref } from 'vue';
import { isClient } from '~/utils/client';
import { safeT } from '~/utils/i18n';
// The store needs a stable module specifier so tests can vi.mock the bridge;
// the unimport injection is compile-time and leaves bare symbols unmockable.
// eslint-disable-next-line @typescript-eslint/no-restricted-imports
import { checkHealth } from '~/composables/bridge/health';

/**
 * Network / backend connectivity (event-driven, based on WebSocket heartbeat liveness detection).
 *
 * Responsibilities:
 *  1. Ensure the `/sessions/ws` session-push singleton is established (ws.ts has a built-in 10s
 *     application-layer ping/pong heartbeat + 5s auto-reconnect) and subscribe to its mitt events
 *     to reflect backend reachability:
 *       - `ws:connected`      -> backendStatus = 'ok' (info toast when recovering from unavailable)
 *       - `ws:disconnected`   -> backendStatus = 'down' (warn toast on first failure)
 *  2. Listen to the browser's online/offline events to maintain isOnline (on offline, also mark the
 *     backend unreachable per the rules below; on online, do not optimistically mark ok — the
 *     WS reconnect events make that call).
 *  3. Pop global toasts on state changes (all deduplicated via the lastReachable "edge": within a
 *     reconnect loop, ws:disconnected firing repeatedly every 5s never re-triggers a toast):
 *       - Network lost        -> warn  `connection.offline`
 *       - Backend unreachable -> warn  `connection.backendDown`
 *       - Recovered           -> info  `connection.backOnline`
 *
 * Timeliness semantics:
 *  - Backend process crash (TCP drops immediately): the banner appears within ~ms–5s (onclose ->
 *    ws:disconnected); suspended process (TCP stays open, frames unanswered): appears within
 *    ~15–30s (two consecutive pong timeouts = 10s heartbeat interval + 5s timeout window × 2).
 *
 * Design constraints:
 *  - Every action is a safe no-op when `import.meta.client === false` or when monitoring has not started.
 *  - stopConnectionWatch only removes this store's mitt subscriptions and window listeners; it never
 *    closes the WS singleton (other consumers such as NotificationDialog still use the same connection).
 *  - The i18n `t` falls back safely to returning the key unchanged outside Nuxt context.
 */

/** Backend service connection status: 'unknown' | 'ok' | 'down'. */
export type BackendStatus = 'unknown' | 'ok' | 'down';

/** i18n keys, corresponding to connection.* in locales/*.json. */
const OFF_LINE_KEY = 'connection.offline';
const BACKEND_DOWN_KEY = 'connection.backendDown';
const BACK_ONLINE_KEY = 'connection.backOnline';

export const useConnectionStore = defineStore('connection', () => {
  /** Network online state (initialized from the browser's navigator.onLine; assumed online until proven otherwise). */
  const isOnline = ref(true);

  /** Backend health status. */
  const backendStatus = ref<BackendStatus>('unknown');

  /** Whether monitoring has started (idempotence flag: prevents duplicate mitt / window event subscriptions). */
  const watching = ref(false);

  /** Last observed overall reachability state (network loss and backend-unreachable share the same
   *  "edge" determination, used to deduplicate toasts and trigger the "recovered" toast). */
  const lastReachable = ref<boolean | null>(null);

  /** Latched once the first successful backend connection is observed. */
  const initialConnectDone = ref(false);
  /** True until the first connection succeeds (drives the connecting splash). */
  const initialConnecting = computed(() => !initialConnectDone.value);

  /** Sync the browser online state once (browser environment). */
  function syncBrowserOnline(): void {
    if (!isClient()) return;
    const onLine = typeof navigator !== 'undefined' ? navigator.onLine : true;
    isOnline.value = onLine === true;
  }

  /**
   * WS connection established (ws:connected): mark the backend as ok.
   * If it was previously unavailable (network lost / backend unreachable), pop the "recovered" info toast;
   * lastReachable edge deduplication — neither the first connection (null -> true) nor already-ok (true -> true) pops a toast.
   */
  function handleWsUp(): void {
    backendStatus.value = 'ok';
    initialConnectDone.value = true;
    if (lastReachable.value === false) {
      // Was unavailable before, now recovered
      toastInfo(safeT(BACK_ONLINE_KEY));
    }
    lastReachable.value = true;
  }

  /**
   * WS connection lost (ws:disconnected): mark the backend as down.
   * When the browser is offline (navigator.onLine === false), also set isOnline = false;
   * the toast text distinguishes network loss / backend-unreachable; lastReachable edge deduplication
   * ensures the disconnect event arriving repeatedly every 5s within a reconnect loop never re-pops a toast.
   */
  function handleWsDown(): void {
    // Signed out while enforcement is on: the socket CANNOT connect (no session
    // → no ticket), and its refusal says nothing about the backend. Reporting
    // "backend unreachable" on the login page would be a lie the user cannot act on.
    const auth = useAuthStore();
    if (auth.authRequired === true && !auth.user) return;
    const offLine = typeof navigator !== 'undefined' && navigator.onLine === false;
    if (offLine) {
      isOnline.value = false;
    }
    backendStatus.value = 'down';
    if (lastReachable.value !== false) {
      lastReachable.value = false;
      toastWarn(safeT(offLine ? OFF_LINE_KEY : BACKEND_DOWN_KEY));
    }
  }

  /** Browser back online (window online event): only sync isOnline.
   *  Do not optimistically mark the backend ok — the connection has not been rebuilt yet;
   *  the subsequent ws:connected event makes that call. */
  function handleBrowserOnline(): void {
    syncBrowserOnline();
  }

  /** Browser offline (window offline event): sync isOnline and mark the backend unreachable following
   *  handleWsDown's edge rules (first trigger pops the connection.offline warn toast). */
  function handleBrowserOffline(): void {
    syncBrowserOnline();
    handleWsDown();
  }

  /**
   * Banner state for the global connectivity banner.
   *
   * Live evidence beats the browser hint: `navigator.onLine` is unreliable in
   * embedded webviews and containers (it can report offline while the app is
   * fully reachable — this host's Chromium always does), so a live WS heartbeat
   * (`backendStatus === 'ok'`) suppresses the banner entirely, and a DEAD
   * socket (`'down'`) is reported as the backend being unreachable — which is
   * the actionable truth for a loopback backend, and the only thing the user
   * can act on. The offline hint only fills in while the socket has no verdict
   * yet (`'unknown'`).
   */
  const bannerState = computed<'hidden' | 'offline' | 'backend-down'>(() => {
    if (backendStatus.value === 'ok') return 'hidden';
    if (backendStatus.value === 'down') return 'backend-down';
    if (isOnline.value === false) return 'offline';
    return 'hidden';
  });

  /**
   * Manually re-sync connectivity state once.
   *
   * The live WS readyState is the first arbiter: OPEN -> ok. A CLOSED socket
   * that already HAS a verdict keeps it ('down') — the heartbeat reconnect loop
   * owns that state. Only the UNDECIDED state ('unknown': no connection yet, no
   * event since start) asks the backend directly, with one silent `GET /health`
   * probe — the client half of the health endpoint (design concept #22). No
   * toasts are popped (toasts are left to the WS events' edge logic as the
   * single arbiter).
   */
  async function checkConnectivity(): Promise<void> {
    if (!isClient()) return;

    syncBrowserOnline();

    // Read the WS singleton's live connection state (no network request): OPEN -> ok
    if (isSessionWsOpen()) {
      backendStatus.value = 'ok';
      initialConnectDone.value = true;
      return;
    }
    if (backendStatus.value !== 'unknown') {
      backendStatus.value = 'down';
      return;
    }
    try {
      const healthy = (await checkHealth()).healthy;
      backendStatus.value = healthy ? 'ok' : 'down';
      if (healthy) initialConnectDone.value = true;
    } catch (e) {
      logUtil.e('[connection] health probe failed:', e);
      backendStatus.value = 'down';
    }
  }

  /**
   * Start connectivity monitoring (event-driven).
   *
   * @returns Stop handle; calling it removes this store's mitt subscriptions and window listeners
   *   (does not close the WS singleton).
   */
  function startConnectionWatch(): () => void {
    // Not a client: return an empty stop function without starting any monitoring
    if (!isClient()) {
      return () => {};
    }

    // Already started: return the same stop handle (idempotent, no duplicate subscriptions)
    if (watching.value) {
      return () => stopConnectionWatch();
    }

    watching.value = true;

    // 1) Ensure the /sessions/ws singleton exists and its heartbeat / auto-reconnect loop is running.
    //    Do not depend on components like NotificationDialog to establish the connection first, and do
    //    not call closeWs() here (the singleton lifecycle belongs to ws.ts; closing it would break other consumers).
    const singleton = useWs();

    // 2) Subscribe to the WS connection events (referenced in pairs, removed by stopConnectionWatch)
    on('ws:connected', handleWsUp);
    on('ws:disconnected', handleWsDown);

    // 3) Browser network events: offline -> network-loss handling; online -> only sync isOnline
    window.addEventListener('online', handleBrowserOnline);
    window.addEventListener('offline', handleBrowserOffline);

    // 4) Initial state convergence: if the singleton is already connected (an existing connection will
    //    not emit ws:connected again), mark ok immediately; otherwise resolve the undecided state
    //    with ONE /health probe instead of waiting for the first WS event.
    if (singleton.isConnected.value === true || singleton.ws.value?.readyState === WebSocket.OPEN) {
      handleWsUp();
    } else {
      void checkConnectivity();
    }

    return () => stopConnectionWatch();
  }

  /**
   * Stop connectivity monitoring and remove subscriptions. Idempotent.
   *
   * Note: this only removes this store's mitt subscriptions and window listeners; it does **not**
   * close the /sessions/ws singleton — that connection is shared application-wide (NotificationDialog
   * and others also consume it), and closing it would break them.
   */
  function stopConnectionWatch(): void {
    if (!watching.value) {
      return;
    }
    off('ws:connected', handleWsUp);
    off('ws:disconnected', handleWsDown);
    window.removeEventListener('online', handleBrowserOnline);
    window.removeEventListener('offline', handleBrowserOffline);
    watching.value = false;
  }

  /**
   * Test-only: reset the store singleton's private state (test isolation, never call from production code).
   * The key is `lastReachable` — it drives the "failure / recovered toast" edge determination; if it
   * leaks across test cases, a down state left by a previous case makes the next case's failure be
   * misjudged as "recovered" (or vice versa, missing a toast).
   */
  function _resetStateForTest(): void {
    isOnline.value = true;
    backendStatus.value = 'unknown';
    lastReachable.value = null;
    initialConnectDone.value = false;
    stopConnectionWatch();
  }

  return {
    isOnline,
    backendStatus,
    bannerState,
    initialConnectDone,
    initialConnecting,
    startConnectionWatch,
    stopConnectionWatch,
    checkConnectivity,
    _resetStateForTest
  };
});
