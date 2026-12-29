import { defineStore } from 'pinia';
import { ref } from 'vue';
import type { SubagentRun } from '~/composables/bridge';
import { isRunning } from '~/utils/subagent';

/**
 * Background-task state store: the shared singleton reactive lists.
 *
 * The store is a singleton by construction: every component gets the same
 * reactive state, and the WS subscription / Dexie sync live in
 * `composables/subagent-sync.ts` (which calls into this store).
 *
 * The task-DETAIL tab (tree + flow graph + run detail pane) was removed; the
 * lists stay because the toolbar's tasks button (its active badge + popover)
 * reads them and the planned activity view reuses them.
 */

export const useSubagentStore = defineStore('subagent', () => {
  // ── State ────────────────────────────────────────────────────────────────

  /** Subagent run record list (filtered to the current session; used by the chat page jump bar / sidebar red dot to detect this session's tasks) */
  const taskRuns = ref<SubagentRun[]>([]);
  /** Global subagent run record list (all sessions included; used by the toolbar's tasks button to show tasks from every session) */
  const allTaskRuns = ref<SubagentRun[]>([]);
  /** Background tasks currently loading */
  const taskLoading = ref(false);
  /** Timestamp of the last successful fetch (ms) */
  const lastTasksFetchedAt = ref<number>(0);
  /** Whether a "background tasks" realtime message has ever been received (avoids duplicate full fetches on first paint / reconnect) */
  const subagentWsReady = ref(false);
  /** Set of bare UUIDs of sessions that "still exist".
   *  Data source: the authoritative server `/sessions` list + local Dexie session placeholders; populated by loadSubagentValidSessions().
   *  Purpose: lets a consumer hide a "back to session" target that no longer exists. */
  const subagentValidSessionIds = ref<Set<string>>(new Set());
  /** run_id the agent-activity tab currently shows (null when no tab is open). */
  const activeActivityRunId = ref<string | null>(null);

  /**
   * Point the activity tab at one run (null clears it when the tab closes).
   * @param runId Run under watch, or null.
   */
  function setActiveActivityRun(runId: string | null): void {
    activeActivityRunId.value = runId;
  }

  /**
   * Replace the session-filtered run list.
   * @param runs Runs belonging to the current session.
   */
  function setTaskRuns(runs: SubagentRun[]): void {
    taskRuns.value = runs;
  }

  /**
   * Replace the global (all-sessions) run list.
   * @param runs Runs across all sessions.
   */
  function setAllTaskRuns(runs: SubagentRun[]): void {
    allTaskRuns.value = runs;
  }

  /**
   * Replace both lists from one Dexie cache snapshot so they never diverge.
   * @param sessionRuns Session-filtered runs.
   * @param allRuns All-sessions runs.
   */
  function setCachedRuns(sessionRuns: SubagentRun[], allRuns: SubagentRun[]): void {
    taskRuns.value = sessionRuns;
    allTaskRuns.value = allRuns;
  }

  /**
   * Toggle the loading indicator for background-task fetches.
   * @param loading Whether a fetch is in flight.
   */
  function setTaskLoading(loading: boolean): void {
    taskLoading.value = loading;
  }

  /**
   * Record the timestamp of the last successful backend fetch.
   * @param timestamp Epoch milliseconds of the fetch.
   */
  function setLastTasksFetchedAt(timestamp: number): void {
    lastTasksFetchedAt.value = timestamp;
  }

  /**
   * Mark whether the `/subagents/ws` ready handshake has been seen.
   * @param ready Whether the ready frame arrived.
   */
  function setSubagentWsReady(ready: boolean): void {
    subagentWsReady.value = ready;
  }

  /**
   * Replace the set of session ids that still exist on the server.
   * @param ids Valid session ids.
   */
  function setSubagentValidSessionIds(ids: Set<string>): void {
    subagentValidSessionIds.value = ids;
  }

  /**
   * Merge a freshly steered run into both lists without waiting for the next WS frame.
   * @param updated Fresh run record from the backend.
   */
  function mergeRun(updated: SubagentRun): void {
    const merge = (list: SubagentRun[]): SubagentRun[] =>
      list.map(entry => (entry.run_id === updated.run_id ? { ...entry, ...updated } : entry));
    taskRuns.value = merge(taskRuns.value);
    allTaskRuns.value = merge(allTaskRuns.value);
  }

  return {
    // State
    taskRuns,
    allTaskRuns,
    taskLoading,
    lastTasksFetchedAt,
    subagentWsReady,
    subagentValidSessionIds,
    activeActivityRunId,
    // Behavior
    isRunning,
    setActiveActivityRun,
    setTaskRuns,
    setAllTaskRuns,
    setCachedRuns,
    setTaskLoading,
    setLastTasksFetchedAt,
    setSubagentWsReady,
    setSubagentValidSessionIds,
    mergeRun
  };
});
