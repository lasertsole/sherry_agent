/**
 * Interface test stubs: Super-Agent run history + per-run chat drill-down.
 *
 * `SA-Uxx` ids are the retired 2026-11-29 plan's acceptance matrix; the
 * contracts are pinned here.
 */
import { existsSync } from 'node:fs';
import path from 'node:path';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { ref } from 'vue';

const bridge = vi.hoisted(() => ({ getHistory: vi.fn(), steerSubagentRun: vi.fn() }));
vi.mock('~/composables/bridge/session', () => bridge);

vi.mock('~/composables/subagent-sync', () => ({
  normalizeSessionKey: (key: string | null | undefined) => {
    if (!key) return null;
    for (const prefix of ['agent:main:session:', 'agent:subagent:']) {
      if (key.startsWith(prefix)) return key.slice(prefix.length) || null;
    }
    return key;
  },
  refreshFromCache: vi.fn(async () => {}),
  setupSubagentWs: vi.fn()
}));

import { useSubagentStore } from '@/stores/subagent';
import { useSubagentHistory } from '@/composables/use-subagent-history';
import { getHistory } from '~/composables/bridge/session';
import SuperagentPage from '@/pages/superagent/index.vue';

type RunInput = {
  runId: string;
  agentId?: string;
  label?: string;
  depth?: number;
  status?: string;
  startedAt: number | null;
  endedAt?: number | null;
  child?: string;
};

function makeRun(input: RunInput) {
  return {
    run_id: input.runId,
    child_session_key: input.child ?? `agent:subagent:${input.runId}`,
    requester_session_key: 'agent:main:session:parent',
    task: `task ${input.runId}`,
    label: input.label ?? input.runId,
    agent_id: input.agentId ?? input.runId,
    depth: input.depth ?? 1,
    role: 'researcher',
    execution: {
      status: input.status ?? 'DONE',
      started_at: input.startedAt,
      ended_at: input.endedAt !== undefined ? input.endedAt : input.startedAt,
      outcome: input.status === 'RUNNING' ? null : { status: 'OK', error: null }
    },
    completion: { required: false, result_text: null, captured_at: null },
    delivery: { status: 'DELIVERED' }
  };
}

const nav = vi.hoisted(() => ({ route: null as null | ReturnType<typeof ref>, replace: vi.fn(), push: vi.fn() }));
const fetchMock = vi.hoisted(() => vi.fn());

async function mountPage() {
  const wrapper = mount(SuperagentPage, {
    global: {
      stubs: {
        SubagentTrajectory: {
          name: 'SubagentTrajectory',
          props: ['sessionId'],
          template: '<div data-test="stub-trajectory" :data-session="sessionId" />'
        }
      }
    }
  });
  await flushPromises();
  return wrapper;
}

beforeEach(() => {
  setActivePinia(createPinia());
  bridge.getHistory.mockReset();
  bridge.getHistory.mockResolvedValue([]);
  bridge.steerSubagentRun.mockReset();
  nav.route = ref({ query: {}, params: {}, path: '/en/superagent' });
  nav.replace.mockReset();
  nav.push.mockReset();
  fetchMock.mockReset();
  fetchMock.mockResolvedValue({
    ok: true,
    status: 200,
    json: async () => ({ paused: false, load: { running: 0 } })
  });
  vi.stubGlobal('useRoute', () => nav.route!.value);
  vi.stubGlobal('useRouter', () => ({ replace: nav.replace, push: nav.push }));
  vi.stubGlobal('useRuntimeConfig', () => ({ public: { superagentUrl: 'http://127.0.0.1:3082' } }));
  vi.stubGlobal('fetch', fetchMock);
});

describe('SuperAgent 运行历史（SA-U01/U02）', () => {
  it('SA-U01 orders runs newest-first and pins running runs to the top', () => {
    const store = useSubagentStore();
    store.allTaskRuns = [
      makeRun({ runId: 'old', startedAt: 1_700_000_000_000 }),
      makeRun({ runId: 'new', startedAt: 1_700_000_020_000 }),
      makeRun({ runId: 'running', startedAt: 1_700_000_010_000, status: 'RUNNING', endedAt: null })
    ];

    const history = useSubagentHistory();
    expect(history.orderedRuns.value.map(run => run.run_id)).toEqual(['running', 'new', 'old']);
  });

  it('SA-U01 breaks same-timestamp ties by run_id so the list never jitters', () => {
    const store = useSubagentStore();
    store.allTaskRuns = [
      makeRun({ runId: 'b', startedAt: 1_700_000_000_000 }),
      makeRun({ runId: 'a', startedAt: 1_700_000_000_000 })
    ];

    expect(useSubagentHistory().orderedRuns.value.map(run => run.run_id)).toEqual(['a', 'b']);
  });

  it('SA-U02 groups by agent while keeping per-group time order', () => {
    const store = useSubagentStore();
    store.allTaskRuns = [
      makeRun({ runId: 'a-1', agentId: 'alpha', startedAt: 1_700_000_000_000 }),
      makeRun({ runId: 'b-1', agentId: 'beta', startedAt: 1_700_000_030_000 }),
      makeRun({ runId: 'a-2', agentId: 'alpha', startedAt: 1_700_000_020_000 })
    ];

    const groups = useSubagentHistory().expertGroups.value;
    expect(groups.map(group => group.key)).toEqual(['beta', 'alpha']);
    expect(groups.find(group => group.key === 'alpha')?.runs.map(run => run.run_id)).toEqual(['a-2', 'a-1']);
  });
});

describe('SuperAgent 子会话下钻（SA-U03~U05/U07）', () => {
  it('SA-U03 selects a run and loads its chat with a normalized session key', async () => {
    const store = useSubagentStore();
    store.allTaskRuns = [makeRun({ runId: 'r1', child: 'agent:subagent:child-1' })];
    bridge.getHistory.mockResolvedValue([
      { role: 'user', content: 'first', timestamp: '2026-11-29T00:00:00Z' },
      { role: 'assistant', content: 'second', timestamp: '2026-11-29T00:00:01Z' }
    ]);

    const history = useSubagentHistory();
    history.selectRun('r1');
    expect(store.activeActivityRunId).toBe('r1');

    await history.loadChat('r1');
    expect(getHistory).toHaveBeenCalledWith('child-1');
    expect(history.chat.value.map(message => message.content)).toEqual(['first', 'second']);
    expect(history.chatError.value).toBeNull();
  });

  it('SA-U04 exposes an explicit empty state instead of a blank pane', async () => {
    const store = useSubagentStore();
    store.allTaskRuns = [makeRun({ runId: 'r2' })];
    bridge.getHistory.mockResolvedValue([]);

    const history = useSubagentHistory();
    await history.loadChat('r2');
    expect(history.chat.value).toEqual([]);
    expect(history.chatStatus.value).toBe('empty');
  });

  it('SA-U05 surfaces a load failure and keeps the retry path usable', async () => {
    const store = useSubagentStore();
    store.allTaskRuns = [makeRun({ runId: 'r3' })];
    bridge.getHistory.mockRejectedValueOnce(new Error('history down'));

    const history = useSubagentHistory();
    await history.loadChat('r3');
    expect(history.chatStatus.value).toBe('error');
    expect(history.chatError.value).toContain('history down');

    bridge.getHistory.mockResolvedValueOnce([{ role: 'assistant', content: 'recovered', timestamp: null }]);
    await history.loadChat('r3');
    expect(history.chatStatus.value).toBe('ready');
    expect(history.chat.value[0]?.content).toBe('recovered');
  });

  it('SA-U07 clears the shared selection when the detail tab closes', () => {
    const store = useSubagentStore();
    store.allTaskRuns = [makeRun({ runId: 'r4' })];
    const history = useSubagentHistory();
    history.selectRun('r4');
    history.selectRun(null);
    expect(store.activeActivityRunId).toBeNull();
    expect(history.selectedRun.value).toBeNull();
  });
});

describe('SuperAgent 运行控制台（SA-U08~U11）', () => {
  it('SA-U08 ?runId= deep-link restores the run and selecting another updates the URL', async () => {
    const store = useSubagentStore();
    store.allTaskRuns = [
      makeRun({ runId: 'r1', startedAt: 1_700_000_020_000 }),
      makeRun({ runId: 'r2', startedAt: 1_700_000_010_000 })
    ];
    (nav.route!.value as { query: Record<string, string> }).query = { runId: 'r1' };

    const wrapper = await mountPage();
    expect(store.activeActivityRunId).toBe('r1');
    expect(wrapper.get('[data-test="superagent-detail-title"]').text()).toContain('r1');

    await wrapper.get('[data-test="superagent-run-r2"] [data-test="superagent-run-select"]').trigger('click');
    await flushPromises();
    expect(store.activeActivityRunId).toBe('r2');
    expect(nav.replace).toHaveBeenCalledWith({ query: { runId: 'r2' } });
  });

  it('SA-U09 chat / trajectory / summary / steer tabs coexist and switch panels', async () => {
    const store = useSubagentStore();
    store.allTaskRuns = [makeRun({ runId: 'r1', startedAt: 1_700_000_000_000 })];

    const wrapper = await mountPage();
    await wrapper.get('[data-test="superagent-run-r1"] [data-test="superagent-run-select"]').trigger('click');
    await flushPromises();
    for (const tab of ['chat', 'trajectory', 'summary', 'steer']) {
      expect(wrapper.find(`[data-test="superagent-detail-tab-${tab}"]`).exists()).toBe(true);
    }
    await wrapper.get('[data-test="superagent-detail-tab-trajectory"]').trigger('click');
    expect(wrapper.get('[data-test="superagent-detail-trajectory"]').exists()).toBe(true);
    await wrapper.get('[data-test="superagent-detail-tab-summary"]').trigger('click');
    expect(wrapper.get('[data-test="superagent-detail-summary"]').text()).toContain('r1');
    await wrapper.get('[data-test="superagent-detail-tab-steer"]').trigger('click');
    expect(wrapper.get('[data-test="superagent-detail-steer-disabled"]').exists()).toBe(true);
  });

  it('SA-U10 the rail renders 50 rows and load-more reveals the next page', async () => {
    const store = useSubagentStore();
    store.allTaskRuns = Array.from({ length: 60 }, (_, index) =>
      makeRun({ runId: `run-${String(index).padStart(2, '0')}`, startedAt: 1_700_000_000_000 + index })
    );

    const wrapper = await mountPage();
    expect(wrapper.findAll('[data-test="superagent-run-select"]')).toHaveLength(50);
    expect(wrapper.get('[data-test="superagent-load-more"]').exists()).toBe(true);

    await wrapper.get('[data-test="superagent-load-more"]').trigger('click');
    await flushPromises();
    expect(wrapper.findAll('[data-test="superagent-run-select"]')).toHaveLength(60);
  });

  it('SA-U11 packaged e2e feature exists', () => {
    expect(existsSync(path.join(process.cwd(), 'e2e/packaged/features/f68-subagent-history.mjs'))).toBe(true);
  });
});
