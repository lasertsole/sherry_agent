/**
 * Backend (server file + WS live stream) log viewer state machine for the log
 * viewer (extracted from `LogsPanel.vue` as part of F4). Server log directory
 * type → unified type mega-bucket, then per-"date + PID" buckets mapping one
 * bucket to one real `.log` file on the backend.
 *
 * Bridge helpers stay auto-imported so test mocks of `~/composables/bridge`
 * continue to intercept reads and stream opening.
 */
import { computed, nextTick, ref } from 'vue';
import type { LogFileInfo, LogStreamFrame } from '@/composables/bridge';
import type { ClientLogBucket, ClientLogType } from '@/composables/clientLog';
import { logUtil } from '~/utils/log';

/** Rendered log line (includes the level, used for coloring). */
export interface LogLine {
  level: string;
  text: string;
}

/** Server log bucket view row: one row per real `.log` file on the backend. */
interface ServerLogBucket extends ClientLogBucket {
  file: string;
  path: string;
  pid: string;
  date: string;
}

/**
 * Server log directory type → unified type mega-bucket: info → log (INFO stream).
 * @param kind
 */
const kindToType = (kind: string): ClientLogType => (kind === 'info' ? 'log' : (kind as ClientLogType));

/** Parse the server log filename `{kind}_{YYYY-MM-DD}_{pid}.log`. */
const LOG_FILENAME_RE = /^(?<kind>info|all|error)_(?<date>\d{4}-\d{2}-\d{2})_(?<pid>\d+)\.log$/;

/**
 * Infer the level from a raw log text line (used for coloring).
 * @param text
 */
const inferLevel = (text: string): string => {
  const m = text.match(/\b(TRACE|DEBUG|INFO|SUCCESS|WARNING|ERROR|CRITICAL)\b/);
  return m?.[1] ?? 'INFO';
};

/**
 * Tailwind color classes for a log level (dark-mode aware).
 * @param level
 */
export const levelClass = (level: string): string => {
  const lv = (level || '').toUpperCase();
  if (lv === 'TRACE' || lv === 'DEBUG') return 'text-gray-500 dark:text-gray-400';
  if (lv === 'SUCCESS') return 'text-green-600 dark:text-green-400';
  if (lv === 'WARNING') return 'text-amber-600 dark:text-amber-400';
  if (lv === 'ERROR' || lv === 'CRITICAL') return 'text-red-600 dark:text-red-400';
  return 'text-gray-800 dark:text-gray-200';
};

export const formatLine = (line: LogLine): string => line.text;

/**
 * Create the backend log state, bucket hierarchy, file reader and WS live stream.
 * @param maxLines
 */
export function useServerLogs(maxLines: number) {
  const logFiles = ref<LogFileInfo[]>([]);
  const loadingFiles = ref(false);
  const loadingContent = ref(false);
  const lines = ref<LogLine[]>([]);
  const live = ref(false);
  const autoScroll = ref(true);
  const wsStatus = ref<'idle' | 'connecting' | 'connected'>('idle');

  const serverLogTypes = ref<ClientLogType[]>([...CLIENT_LOG_TYPES]);
  const serverSelectedType = ref<ClientLogType>('all');
  const serverBuckets = ref<ServerLogBucket[]>([]);
  const serverSelectedDate = ref<string | null>(null);
  const serverSelectedPid = ref<string | null>(null);

  const consoleRef = ref<HTMLElement | null>(null);
  let streamHandle: { close: () => void } | null = null;
  let userScrolledUp = false;

  /** Date column: all dates under the type, descending. */
  const serverDates = computed<string[]>(() => {
    const set = new Set(serverBuckets.value.map(b => b.date));
    return [...set].sort((a, b) => b.localeCompare(a));
  });

  /** PID list: buckets under the selected date, sorted by PID ascending. */
  const serverPidsForDate = computed<ServerLogBucket[]>(() =>
    serverBuckets.value.filter(b => b.date === serverSelectedDate.value).sort((a, b) => a.pid.localeCompare(b.pid))
  );

  /** Currently resolved bucket (pinpointed to a concrete file via date + PID). */
  const resolvedServerBucket = computed<ServerLogBucket | null>(
    () =>
      serverBuckets.value.find(b => b.date === serverSelectedDate.value && b.pid === serverSelectedPid.value) ?? null
  );

  const serverSelectedBucket = computed<string | null>(() => resolvedServerBucket.value?.name ?? null);
  const serverSelectedBucketIsCurrent = computed<boolean>(() => !!resolvedServerBucket.value?.is_current);
  const serverSelectedFilePath = computed<string | null>(() => resolvedServerBucket.value?.path ?? null);

  const frameMatchesSelectedType = (level: string): boolean =>
    serverSelectedType.value === 'all' || levelToType(level) === serverSelectedType.value;

  const scrollToBottom = async () => {
    if (!autoScroll.value || userScrolledUp) return;
    await nextTick();
    const el = consoleRef.value;
    if (el) el.scrollTop = el.scrollHeight;
  };

  const onConsoleScroll = () => {
    const el = consoleRef.value;
    if (!el) return;
    userScrolledUp = el.scrollHeight - el.scrollTop - el.clientHeight > 40;
  };

  /**
   * Append live-stream lines, dropping the oldest when over the cap.
   * @param newLines
   */
  const appendLines = (newLines: LogLine[]) => {
    if (newLines.length === 0) return;
    lines.value = [...lines.value, ...newLines];
    if (lines.value.length > maxLines) {
      lines.value = lines.value.slice(lines.value.length - maxLines);
    }
    void scrollToBottom();
  };

  /**
   * Bucketing by "date + PID": every real log file of the type becomes one bucket.
   * @param type
   */
  const buildServerBucketsForType = (type: ClientLogType): ServerLogBucket[] => {
    const files = logFiles.value.filter(f => {
      const m = f.name.match(LOG_FILENAME_RE);
      return !!m?.groups && kindToType(m.groups['kind'] ?? '') === type;
    });
    const buckets: ServerLogBucket[] = files.map(f => {
      const m = f.name.match(LOG_FILENAME_RE)!;
      const groups = m.groups!;
      const date = groups['date'] ?? '';
      const pid = groups['pid'] ?? '';
      const [y = 0, mo = 1, d = 1] = date.split('-').map(Number);
      const dayStart = new Date(y, mo - 1, d).getTime();
      return {
        type,
        name: f.name,
        file: f.name,
        path: f.path,
        pid,
        date,
        tsStart: dayStart,
        tsEnd: dayStart + 24 * 60 * 60 * 1000,
        count: 1,
        is_current: f.is_current
      };
    });
    // Still-alive current-process logs first, then date descending and PID ascending.
    buckets.sort((a, b) => {
      if (a.is_current !== b.is_current) return a.is_current ? -1 : 1;
      if (a.date !== b.date) return b.date.localeCompare(a.date);
      return a.pid.localeCompare(b.pid);
    });
    return buckets;
  };

  /** Read the tail content of the currently selected bucket. */
  const loadContent = async () => {
    const path = serverSelectedFilePath.value;
    if (!path) return;
    loadingContent.value = true;
    try {
      const resp = await readLogFile(path);
      if (resp.success) {
        lines.value = resp.content
          .split('\n')
          .filter(l => l.trim().length > 0)
          .map(l => ({ level: inferLevel(l), text: l }));
        void scrollToBottom();
      } else {
        lines.value = [];
      }
    } catch (e) {
      logUtil.e('[LogsPanel] Failed to read log file:', e);
      lines.value = [];
    } finally {
      loadingContent.value = false;
    }
  };

  const loadServerBucketsForType = async (type: ClientLogType) => {
    loadingFiles.value = true;
    try {
      const buckets = buildServerBucketsForType(type);
      serverBuckets.value = buckets;
      const firstBucket = buckets[0];
      if (firstBucket) {
        serverSelectedDate.value = firstBucket.date;
        serverSelectedPid.value = firstBucket.pid;
        await loadContent();
      } else {
        serverSelectedDate.value = null;
        serverSelectedPid.value = null;
        lines.value = [];
      }
    } catch (e) {
      logUtil.e('[LogsPanel] Failed to build server log buckets:', e);
      lines.value = [];
    } finally {
      loadingFiles.value = false;
    }
  };

  /** Load the file list and default-select the "today" type bucket. */
  const loadFileList = async () => {
    loadingFiles.value = true;
    try {
      const resp = await listLogFiles();
      logFiles.value = resp.files ?? [];
      await loadServerBucketsForType(serverSelectedType.value);
    } catch (e) {
      logUtil.e('[LogsPanel] Failed to load log files:', e);
      lines.value = [];
    } finally {
      loadingFiles.value = false;
    }
  };

  const onServerDateChange = async (date: string | null) => {
    stopLive();
    serverSelectedDate.value = date;
    serverSelectedPid.value = null;
    if (date === null) {
      lines.value = [];
      return;
    }
    const pids = serverBuckets.value.filter(b => b.date === date).sort((a, b) => a.pid.localeCompare(b.pid));
    serverSelectedPid.value = pids[0]?.pid ?? null;
    if (pids[0]) await loadContent();
  };

  const onServerPidChange = async (pid: string | null) => {
    stopLive();
    serverSelectedPid.value = pid;
    if (pid === null) {
      lines.value = [];
      return;
    }
    await loadContent();
  };

  const onServerTypeChange = async (type: ClientLogType) => {
    stopLive();
    serverSelectedType.value = type;
    await loadServerBucketsForType(type);
  };

  /** Start the live log stream: only when the "today" bucket is selected. */
  const startLive = () => {
    if (!serverSelectedBucketIsCurrent.value || live.value) return;
    live.value = true;
    wsStatus.value = 'connecting';
    streamHandle = openLogStream(
      (frame: LogStreamFrame) => {
        if (frame.event === 'ready') {
          wsStatus.value = 'connected';
        } else if (frame.event === 'log' && frame.data) {
          wsStatus.value = 'connected';
          if (frameMatchesSelectedType(frame.data.level)) {
            appendLines([
              {
                level: frame.data.level,
                text: `${frame.data.timestamp} | ${frame.data.level.padEnd(8, ' ')} | ${frame.data.message}`
              }
            ]);
          }
        }
      },
      e => {
        logUtil.e('[LogsPanel] Log stream error:', e);
        wsStatus.value = 'idle';
      }
    );
  };

  const stopLive = () => {
    live.value = false;
    wsStatus.value = 'idle';
    streamHandle?.close();
    streamHandle = null;
  };

  const toggleLive = () => {
    if (live.value) stopLive();
    else startLive();
  };

  const clearBackend = () => {
    lines.value = [];
  };

  /** Reset state on tab deactivate. */
  const reset = () => {
    stopLive();
    lines.value = [];
    logFiles.value = [];
    serverBuckets.value = [];
    serverSelectedDate.value = null;
    serverSelectedPid.value = null;
    serverSelectedType.value = 'all';
    userScrolledUp = false;
  };

  return {
    logFiles,
    loadingFiles,
    loadingContent,
    lines,
    live,
    autoScroll,
    wsStatus,
    serverLogTypes,
    serverSelectedType,
    serverBuckets,
    serverDates,
    serverPidsForDate,
    serverSelectedDate,
    serverSelectedPid,
    serverSelectedBucket,
    serverSelectedBucketIsCurrent,
    consoleRef,
    loadFileList,
    loadContent,
    onServerDateChange,
    onServerPidChange,
    onServerTypeChange,
    toggleLive,
    clearBackend,
    onConsoleScroll,
    reset
  };
}
