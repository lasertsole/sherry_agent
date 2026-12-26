/**
 * Frontend (browser console) log history + live stream state machine for the
 * log viewer (extracted from `LogsPanel.vue` as part of F4). The browser
 * console capture is installed by the `client-log` Nuxt plugin at startup, not
 * here: this panel is lazily loaded when its tab is first added.
 *
 * Bridge helpers stay auto-imported so test mocks of `~/composables/clientLog`
 * continue to intercept reads and live subscriptions.
 */
import { computed, nextTick, ref } from 'vue';
import type { ClientLogBucket, ClientLogEntry, ClientLogType } from '@/composables/clientLog';
import { logUtil } from '~/utils/log';

/** Cap on rendered lines: the oldest lines are dropped once exceeded. */
export const MAX_LOG_LINES = 5000;

/** Create the frontend log state, history loaders and live subscription. */
export function useFrontendLogs() {
  const frontendLines = ref<ClientLogEntry[]>([]);
  const logTypes = ref<ClientLogType[]>([]); // fixed order all/log/error
  const buckets = ref<ClientLogBucket[]>([]); // per-day buckets for the current type
  const selectedType = ref<ClientLogType>('all');
  const selectedBucket = ref<string | null>(null);
  const loadingTypes = ref(false);
  const loadingBucketContent = ref(false);
  const frontendLive = ref(false);
  const frontendAutoScroll = ref(true);
  const frontendConsoleRef = ref<HTMLElement | null>(null);
  let frontendUserScrolledUp = false;
  let unsubscribeFrontend: (() => void) | null = null;

  /** Currently selected type bucket (resolved from selectedType + selectedBucket). */
  const selectedClientBucket = computed<ClientLogBucket | null>(() => {
    if (!selectedBucket.value) return null;
    return buckets.value.find(x => x.name === selectedBucket.value) ?? null;
  });

  /** Whether the selected bucket is "today" (only it can receive live pushes). */
  const selectedBucketIsCurrent = computed<boolean>(() => !!selectedClientBucket.value?.is_current);

  const entryMatchesSelectedType = (entry: ClientLogEntry): boolean =>
    selectedType.value === 'all' || typeOfEntry(entry) === selectedType.value;

  const scrollFrontendToBottom = async () => {
    if (!frontendAutoScroll.value || frontendUserScrolledUp) return;
    await nextTick();
    const el = frontendConsoleRef.value;
    if (el) el.scrollTop = el.scrollHeight;
  };

  const onFrontendScroll = () => {
    const el = frontendConsoleRef.value;
    if (!el) return;
    frontendUserScrolledUp = el.scrollHeight - el.scrollTop - el.clientHeight > 40;
  };

  /**
   * Live-append new frontend logs while the tab is mounted.
   * @param entry
   */
  const handleFrontendEntry = (entry: ClientLogEntry) => {
    if (!entryMatchesSelectedType(entry)) return;
    frontendLines.value.push(entry);
    if (frontendLines.value.length > MAX_LOG_LINES) {
      frontendLines.value.splice(0, frontendLines.value.length - MAX_LOG_LINES);
    }
    void scrollFrontendToBottom();
  };

  /** Load the type dropdown (fixed all/log/error, each with a count). */
  const loadTypeList = async () => {
    loadingTypes.value = true;
    try {
      const infos = await listClientLogTypes();
      logTypes.value = infos.map(i => i.type);
      await onTypeChange(selectedType.value);
    } catch (e) {
      logUtil.e('[LogsPanel] Failed to load client log types:', e);
      logTypes.value = ['all', 'log', 'error'];
      frontendLines.value = [];
    } finally {
      loadingTypes.value = false;
    }
  };

  /**
   * Type switch: reload the bucket list for that type and default-select "today".
   * @param type
   */
  const loadBucketsForType = async (type: ClientLogType) => {
    loadingBucketContent.value = true;
    try {
      buckets.value = await listClientLogBucketsForType(type);
      const firstBucket = buckets.value[0];
      if (firstBucket) {
        selectedBucket.value = firstBucket.name;
        await loadBucketContent();
      } else {
        selectedBucket.value = null;
        frontendLines.value = [];
      }
    } catch (e) {
      logUtil.e('[LogsPanel] Failed to load client log buckets:', e);
      frontendLines.value = [];
    } finally {
      loadingBucketContent.value = false;
    }
  };

  /** Content of the currently selected bucket (newest first). */
  const loadBucketContent = async () => {
    const bucket = selectedClientBucket.value;
    if (!bucket) return;
    loadingBucketContent.value = true;
    try {
      frontendLines.value = await readClientLogBucket(bucket, MAX_LOG_LINES);
      void scrollFrontendToBottom();
    } catch (e) {
      logUtil.e('[LogsPanel] Failed to read client log bucket:', e);
      frontendLines.value = [];
    } finally {
      loadingBucketContent.value = false;
    }
  };

  const onTypeChange = async (type: ClientLogType) => {
    stopFrontendLive();
    selectedType.value = type;
    await loadBucketsForType(type);
  };

  const onBucketChange = async (name: string) => {
    stopFrontendLive();
    selectedBucket.value = name;
    await loadBucketContent();
  };

  const subscribeFrontend = () => {
    unsubscribeFrontend?.();
    unsubscribeFrontend = subscribeClientLogs(handleFrontendEntry);
  };

  const teardownFrontend = () => {
    unsubscribeFrontend?.();
    unsubscribeFrontend = null;
  };

  const startFrontendLive = () => {
    if (!selectedBucketIsCurrent.value || frontendLive.value) return;
    frontendLive.value = true;
    subscribeFrontend();
  };

  const stopFrontendLive = () => {
    frontendLive.value = false;
    teardownFrontend();
  };

  /** Toggle the frontend live switch (only available for the "today" bucket). */
  const toggleFrontendLive = () => {
    if (frontendLive.value) stopFrontendLive();
    else startFrontendLive();
  };

  /** Clear frontend logs: IndexedDB history + in-memory buffer + view + console output. */
  const clearFrontend = async () => {
    frontendLines.value = [];
    try {
      await clearClientLogs();
    } catch (e) {
      logUtil.e('[LogsPanel] Failed to clear client log history:', e);
    }
    if (typeof window !== 'undefined' && window.console && typeof window.console.clear === 'function') {
      window.console.clear();
    }
    await loadBucketsForType(selectedType.value);
  };

  /** Reset state on tab deactivate (frontend history is kept for the next viewing). */
  const reset = () => {
    teardownFrontend();
    frontendLive.value = false;
    logTypes.value = [];
    buckets.value = [];
    selectedType.value = 'all';
    selectedBucket.value = null;
    frontendUserScrolledUp = false;
  };

  return {
    frontendLines,
    logTypes,
    buckets,
    selectedType,
    selectedBucket,
    loadingTypes,
    loadingBucketContent,
    frontendLive,
    frontendAutoScroll,
    frontendConsoleRef,
    selectedBucketIsCurrent,
    loadTypeList,
    loadBucketContent,
    onTypeChange,
    onBucketChange,
    toggleFrontendLive,
    clearFrontend,
    onFrontendScroll,
    reset
  };
}
