/**
 * Read model for the Super-Agent run console.
 *
 * The shared `stores/subagent.ts` keeps the raw run lists (they back the
 * toolbar badge and the activity tab). This composable adds the operator-facing
 * view: a deterministic history order, per-agent grouping and the complete
 * chat of the child session a run owns. It deliberately keeps NO second copy of
 * the run records — every call reads the shared store, so WS updates stay live.
 */
import { logUtil } from '~/utils/log';
import { computed, ref } from 'vue';
import type { HistoryMessage } from '~/types/backend/HistoryMessage';
import type { SubagentRun } from '~/composables/bridge';
// Nested bridge modules are not part of Nuxt's auto-import set (same explicit
// import convention as use-subagent-activity.ts).
// eslint-disable-next-line @typescript-eslint/no-restricted-imports
import { getHistory } from '~/composables/bridge/session';
import { useSubagentStore } from '~/stores/subagent';
import { isActiveRun } from '~/utils/subagent';

export interface OrderedSubagentRun extends SubagentRun {
  /** Sort key: started_at, or the end time / now for malformed records. */
  startedAt: number;
  /** Null while the run is still active. */
  endedAt: number | null;
  /** True while the run still owns a slot (RUNNING/INTERRUPTED/PENDING). */
  active: boolean;
}

export interface SubagentRunGroup {
  /** Stable grouping key: agent_id → role → 'unknown'. */
  key: string;
  /** Short label for the rail header. */
  label: string;
  /** Runs of this agent, newest-first. */
  runs: OrderedSubagentRun[];
  /** Most recent activity in this group (used to order the groups). */
  lastActivityAt: number;
}

export interface SubagentChatMessage extends HistoryMessage {
  /** Server order (the history endpoint already returns turns ascending). */
  order: number;
}

export type ChatStatus = 'idle' | 'loading' | 'ready' | 'empty' | 'error';

function timestampOf(run: SubagentRun): number {
  const execution = run?.execution;
  if (typeof execution?.started_at === 'number') return execution.started_at;
  if (typeof execution?.ended_at === 'number') return execution.ended_at;
  return 0;
}

function decorate(run: SubagentRun): OrderedSubagentRun {
  return {
    ...run,
    startedAt: timestampOf(run),
    endedAt: typeof run.execution?.ended_at === 'number' ? run.execution.ended_at : null,
    active: isActiveRun(run)
  };
}

/**
 * Descending by activity; active runs first; run_id is the stable tie-breaker.
 * @param a First run.
 * @param b Second run.
 * @returns Negative when `a` should appear before `b`.
 */
function compareRuns(a: OrderedSubagentRun, b: OrderedSubagentRun): number {
  if (a.active !== b.active) return a.active ? -1 : 1;
  const aTime = Math.max(a.startedAt, a.endedAt ?? 0);
  const bTime = Math.max(b.startedAt, b.endedAt ?? 0);
  if (aTime !== bTime) return bTime - aTime;
  return a.run_id.localeCompare(b.run_id);
}

/** Explicit return surface of useSubagentHistory(). */
type UseSubagentHistoryReturn = {
  orderedRuns: ComputedRef<OrderedSubagentRun[]>;
  expertGroups: ComputedRef<SubagentRunGroup[]>;
  selectedRun: ComputedRef<OrderedSubagentRun | null>;
  chat: Ref<
    { order: number; role: string; content: string; timestamp: string | null }[],
    SubagentChatMessage[] | { order: number; role: string; content: string; timestamp: string | null }[]
  >;
  chatStatus: Ref<ChatStatus, ChatStatus>;
  chatError: Ref<string | null, string | null>;
  selectRun: (runId: string | null) => void;
  loadChat: (runId: string) => Promise<void>;
};

export function useSubagentHistory(): UseSubagentHistoryReturn {
  const store = useSubagentStore();

  /** All known runs in operator order (active first, then newest-first). */
  const orderedRuns = computed<OrderedSubagentRun[]>(() => (store.allTaskRuns ?? []).map(decorate).sort(compareRuns));

  /** Per-agent view of the same runs; groups are ordered by recent activity. */
  const expertGroups = computed<SubagentRunGroup[]>(() => {
    const buckets = new Map<string, OrderedSubagentRun[]>();
    for (const run of orderedRuns.value) {
      const key = run.agent_id || run.role || 'unknown';
      const bucket = buckets.get(key);
      if (bucket) bucket.push(run);
      else buckets.set(key, [run]);
    }
    return [...buckets.entries()]
      .map(([key, runs]) => ({
        key,
        label: runs[0]?.label || key,
        runs,
        lastActivityAt: Math.max(...runs.map(run => Math.max(run.startedAt, run.endedAt ?? 0)))
      }))
      .sort((a, b) => b.lastActivityAt - a.lastActivityAt || a.key.localeCompare(b.key));
  });

  /** The run selected in the shared history/detail tab. */
  const selectedRun = computed<OrderedSubagentRun | null>(
    () => orderedRuns.value.find(run => run.run_id === store.activeActivityRunId) ?? null
  );

  /** Complete chat of the selected run's child session. */
  const chat = ref<SubagentChatMessage[]>([]);
  const chatStatus = ref<ChatStatus>('idle');
  const chatError = ref<string | null>(null);

  /**
   * Select (or clear) the run shown by the detail pane. This writes the same
   * state the right sidebar's `subagentActivity` tab reads, so the toolbar and
   * the run console can never disagree about which run is open.
   * @param runId
   */
  function selectRun(runId: string | null): void {
    store.setActiveActivityRun(runId);
  }

  /**
   * Load the full conversation of a run's child session.
   *
   * `child_session_key` is stored with a transport prefix (`agent:subagent:…`);
   * the history bridge expects the bare id, so normalize before the call.
   * @param runId Run whose chat should be shown.
   * @returns Nothing; the chat state is updated in place.
   */
  async function loadChat(runId: string): Promise<void> {
    const run =
      (store.allTaskRuns ?? []).find(entry => entry.run_id === runId) ??
      (store.taskRuns ?? []).find(entry => entry.run_id === runId) ??
      null;

    chat.value = [];
    chatError.value = null;
    if (!run) {
      chatStatus.value = 'error';
      chatError.value = `运行 ${runId} 已不存在`;
      return;
    }
    const sessionId = normalizeSessionKey(run.child_session_key);
    if (!sessionId) {
      chatStatus.value = 'empty';
      return;
    }

    chatStatus.value = 'loading';
    try {
      const messages = (await getHistory(sessionId)) ?? [];
      chat.value = messages.map((message, order) => ({ ...message, order }));
      chatStatus.value = chat.value.length ? 'ready' : 'empty';
    } catch (error) {
      logUtil.e('[subagent-history] load failed:', sessionId, error);
      chat.value = [];
      chatError.value = String(error);
      chatStatus.value = 'error';
    }
  }

  return {
    orderedRuns,
    expertGroups,
    selectedRun,
    chat,
    chatStatus,
    chatError,
    selectRun,
    loadChat
  };
}
