/**
 * F3: `subagent-sync` updates the shared store through actions, never by
 * reaching into its reactive state fields. These tests pin the action wiring
 * for every sync write path (cache echo, backend fetch, WS handshake, session
 * validation, root-path clear).
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { setActivePinia } from 'pinia';
import { createTestingPinia } from '@pinia/testing';

const repo = vi.hoisted(() => ({
  readCachedRuns: vi.fn(),
  fetchSessionRuns: vi.fn(),
  cacheRuns: vi.fn(),
  getExistingSessionIds: vi.fn(),
  toSubagentRun: vi.fn()
}));
const ws = vi.hoisted(() => ({ useSubagentWs: vi.fn() }));
const bus = vi.hoisted(() => ({ on: vi.fn() }));

vi.mock('~/composables/subagent-repository', () => repo);
vi.mock('~/composables/ws', () => ws);
vi.mock('~/composables/mitt', () => bus);

import { useSubagentStore } from '~/stores/subagent';
import {
  initTasks,
  loadSubagentValidSessions,
  loadTaskRuns,
  refreshFromCache,
  setupSubagentWs
} from '../subagent-sync';

const cachedRun = {
  run_id: 'r1',
  requester_session_key: 'agent:main:session:sid-1',
  child_session_key: 'agent:subagent:r1',
  task: 'do it'
};
const run = { run_id: 'r1', task: 'do it' };

describe('subagent-sync store action wiring', () => {
  beforeEach(() => {
    setActivePinia(createTestingPinia({ stubActions: false }));
    vi.clearAllMocks();
    repo.readCachedRuns.mockResolvedValue([cachedRun]);
    repo.fetchSessionRuns.mockResolvedValue([run]);
    repo.cacheRuns.mockResolvedValue(undefined);
    repo.getExistingSessionIds.mockResolvedValue(new Set(['sid-1']));
    repo.toSubagentRun.mockImplementation((c: { run_id: string; task: string }) => ({
      run_id: c.run_id,
      task: c.task
    }));
  });

  it('refreshFromCache writes both lists via setCachedRuns', async () => {
    const store = useSubagentStore();
    const spy = vi.spyOn(store, 'setCachedRuns');

    await refreshFromCache('sid-1');

    expect(spy).toHaveBeenCalledTimes(1);
    expect(store.allTaskRuns.map(r => r.run_id)).toEqual(['r1']);
    expect(store.taskRuns.map(r => r.run_id)).toEqual(['r1']);
  });

  it('loadTaskRuns toggles loading, updates lists and stamps the fetch time', async () => {
    const store = useSubagentStore();
    const loading = vi.spyOn(store, 'setTaskLoading');
    const cached = vi.spyOn(store, 'setCachedRuns');
    const stamped = vi.spyOn(store, 'setLastTasksFetchedAt');

    await loadTaskRuns('sid-1');

    expect(loading.mock.calls).toEqual([[true], [false]]);
    expect(cached).toHaveBeenCalledTimes(2);
    expect(stamped).toHaveBeenCalledTimes(1);
    expect(store.taskLoading).toBe(false);
    expect(store.lastTasksFetchedAt).toBeGreaterThan(0);
  });

  it('loadSubagentValidSessions uses setSubagentValidSessionIds', async () => {
    const store = useSubagentStore();
    const spy = vi.spyOn(store, 'setSubagentValidSessionIds');

    await loadSubagentValidSessions();

    expect(spy).toHaveBeenCalledWith(new Set(['sid-1']));
    expect(store.subagentValidSessionIds.has('sid-1')).toBe(true);
  });

  it('setupSubagentWs drives the ready flag through setSubagentWsReady', () => {
    const store = useSubagentStore();
    const spy = vi.spyOn(store, 'setSubagentWsReady');
    let onReconnect: (() => void) | undefined;
    ws.useSubagentWs.mockImplementation((options?: { onReconnect?: () => void }) => {
      onReconnect = options?.onReconnect;
    });
    const handlers: Record<string, () => void> = {};
    bus.on.mockImplementation((event: string, handler: () => void) => {
      handlers[event] = handler;
    });

    setupSubagentWs();
    onReconnect?.();
    handlers['ws:subagents:ready']?.();

    expect(spy.mock.calls).toEqual([[false], [true]]);
    expect(store.subagentWsReady).toBe(true);
  });

  it('initTasks clears the session list via setTaskRuns on the root path', () => {
    const store = useSubagentStore();
    const spy = vi.spyOn(store, 'setTaskRuns');
    store.setTaskRuns([run as never]);

    initTasks();

    expect(spy).toHaveBeenCalledWith([]);
    expect(store.taskRuns).toEqual([]);
  });
});
