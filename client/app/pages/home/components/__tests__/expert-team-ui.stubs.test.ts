/**
 * Interface test stubs: expert/team registry + per-expert session drill-down.
 *
 * `ET-Uxx` ids are the retired 2026-11-29 plan's acceptance matrix; the
 * contracts are pinned here.
 * Store contracts and panel wiring are executable; the packaged e2e contract
 * is pinned as a file-existence assertion (the runner drives built resources).
 */
import { existsSync } from 'node:fs';
import path from 'node:path';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';

const api = vi.hoisted(() => ({ fetchApiPayload: vi.fn() }));
vi.mock('@/composables/requestApi', () => api);

const bridge = vi.hoisted(() => ({ getHistory: vi.fn() }));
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

const confirm = vi.hoisted(() => ({ require: vi.fn() }));

import { useExpertRegistryStore } from '@/stores/expert-registry';
import { useTeamRegistryStore } from '@/stores/team-registry';
import { useRightSidebarStore } from '@/stores/right-sidebar';
import { useMeetingStore } from '@/stores/meeting';
import { useSubagentStore } from '@/stores/subagent';
import ExpertEditPanel from '../ExpertEditPanel.vue';
import TeamEditPanel from '../TeamEditPanel.vue';
import ExpertSessionPanel from '../ExpertSessionPanel.vue';

type Call = { url: string; method: string; opts?: Record<string, unknown> };
const calls: Call[] = [];
const routes = new Map<string, (call: Call) => unknown>();

/** PrimeVue is not installed in the Vitest bootstrap; stub every widget used. */
const globalStubs = {
  Button: {
    name: 'Button',
    props: ['label', 'icon', 'severity', 'size', 'text', 'loading', 'disabled'],
    emits: ['click'],
    template: '<button :disabled="disabled" @click="$emit(\'click\')">{{ label }}<slot /></button>'
  },
  InputText: {
    name: 'InputText',
    props: ['modelValue', 'placeholder', 'disabled'],
    emits: ['update:modelValue', 'keyup'],
    template:
      '<input :value="modelValue" :disabled="disabled" :placeholder="placeholder" ' +
      '@input="$emit(\'update:modelValue\', $event.target.value)" />'
  },
  Textarea: {
    name: 'Textarea',
    props: ['modelValue', 'rows'],
    emits: ['update:modelValue'],
    template: '<textarea :value="modelValue" @input="$emit(\'update:modelValue\', $event.target.value)" />'
  },
  Select: {
    name: 'Select',
    props: ['modelValue', 'options'],
    emits: ['update:modelValue'],
    template: '<select :value="modelValue" />'
  },
  MultiSelect: {
    name: 'MultiSelect',
    props: ['modelValue', 'options', 'optionLabel', 'optionValue'],
    emits: ['update:modelValue'],
    template: '<div data-test="stub-multiselect" :data-count="options?.length ?? 0" />'
  },
  InputNumber: {
    name: 'InputNumber',
    props: ['modelValue', 'min', 'max', 'step', 'suffix'],
    emits: ['update:modelValue'],
    template: '<input type="number" :value="modelValue" />'
  },
  ToggleSwitch: {
    name: 'ToggleSwitch',
    props: ['modelValue'],
    emits: ['update:modelValue'],
    template: '<button data-test="stub-toggle" />'
  },
  FormField: {
    name: 'FormField',
    template: '<div class="stub-field"><slot /></div>'
  },
  MessageBubble: {
    name: 'MessageBubble',
    props: ['content', 'speakerName', 'speakerKind', 'thinking'],
    template: '<div class="stub-bubble">{{ content }}</div>'
  }
};

function on(method: string, url: string, handler: (call: Call) => unknown): void {
  routes.set(`${method.toLowerCase()} ${url}`, handler);
}
function fail(method: string, url: string, message: string): void {
  routes.set(`${method.toLowerCase()} ${url}`, () => {
    throw new Error(message);
  });
}

/**
 * Minimal SubagentRun fixture for the expert-session panel.
 * @param runId Run identifier used as the label/id.
 * @param agentId Owning expert; matches the panel's payload name.
 * @param startedAt Start time in ms (drives newest-first ordering).
 * @returns A run record shaped like a backend SubagentRun.
 */
function makeRun(runId: string, agentId: string, startedAt: number) {
  return {
    run_id: runId,
    child_session_key: `agent:subagent:${runId}-child`,
    requester_session_key: 'agent:main:session:parent',
    task: `task ${runId}`,
    label: `label ${runId}`,
    agent_id: agentId,
    depth: 1,
    role: 'executor',
    execution: { status: 'DONE', started_at: startedAt, ended_at: startedAt, outcome: { status: 'OK', error: null } },
    completion: { required: false, result_text: null, captured_at: null },
    delivery: { status: 'DELIVERED' }
  };
}

beforeEach(() => {
  setActivePinia(createPinia());
  calls.length = 0;
  routes.clear();
  api.fetchApiPayload.mockReset();
  api.fetchApiPayload.mockImplementation(async (params: Record<string, unknown>) => {
    const call: Call = {
      url: String(params.url ?? ''),
      method: String(params.method ?? 'get').toLowerCase(),
      opts: params.opts as Record<string, unknown> | undefined
    };
    calls.push(call);
    const handler = routes.get(`${call.method} ${call.url}`);
    if (!handler) throw new Error(`unstubbed ${call.method.toUpperCase()} ${call.url}`);
    return handler(call);
  });
  confirm.require.mockReset();
  vi.stubGlobal('useConfirm', () => confirm);
  bridge.getHistory.mockReset();
  bridge.getHistory.mockResolvedValue([]);
});

describe('专家/团队真实模式错误传播（ET-U01/U02/U03）', () => {
  it('ET-U01 expert CRUD failure writes store.error instead of throwing silently', async () => {
    on('post', '/experts', () => {
      throw new Error('persona required');
    });
    const store = useExpertRegistryStore();
    store.useMock = false;

    await expect(store.create({ ...store.newConfig(), name: 'broken', persona_prompt: '' })).rejects.toThrow(
      'persona required'
    );
    expect(store.error).toContain('persona required');
  });

  it('ET-U02 duplicate mock team names produce an error instead of vanishing', async () => {
    const store = useTeamRegistryStore();
    await store.loadAll();
    const seedName = store.teams[0]!.name;

    await store.create({ name: seedName, description: '', host: 'coordinator', members: [], reusable: true });
    expect(store.teams).toHaveLength(1);
    expect(store.error).toContain(seedName);
  });

  it('ET-U03 a real-mode load failure falls back to mock and flips useMock back', async () => {
    fail('get', '/teams', 'backend down');
    const store = useTeamRegistryStore();
    store.useMock = false;

    await store.loadAll();

    expect(store.error).toContain('backend down');
    expect(store.useMock).toBe(true);
    expect(store.teams.some(team => team.name === 'web-team')).toBe(true);
  });

  it('ET-U01 team save failure is observable on the store', async () => {
    fail('post', '/teams', 'host is not registered');
    const store = useTeamRegistryStore();
    store.useMock = false;

    await expect(
      store.create({ name: 'bad-team', description: '', host: 'nobody', members: [], reusable: true })
    ).rejects.toThrow('host is not registered');
    expect(store.error).toContain('host is not registered');
  });
});

describe('团队会话绑定（ET-U06）', () => {
  it('ET-U06 GET /teams/session surfaces the current binding', async () => {
    on('get', '/teams/session?session_id=s1', () => ({
      binding: { session_id: 's1', team: 'web-team', host: 'coordinator' }
    }));
    const store = useTeamRegistryStore();
    store.useMock = false;

    const binding = await store.getSessionBinding('s1');

    expect(binding?.team).toBe('web-team');
    expect(calls).toContainEqual({
      url: '/teams/session?session_id=s1',
      method: 'get',
      opts: undefined
    });
  });

  it('ET-U06 DELETE /teams/session unbinds and is reflected immediately', async () => {
    on('delete', '/teams/session', () => ({ ok: true }));
    const store = useTeamRegistryStore();
    store.useMock = false;

    const ok = await store.unbindSession('s1');

    expect(ok).toBe(true);
    expect(calls).toContainEqual({
      url: '/teams/session',
      method: 'delete',
      opts: { session_id: 's1' }
    });
    expect(store.sessionBinding).toBeNull();
  });
});

describe('专家会话 tab（ET-U08）', () => {
  it('ET-U08 opening the same expert twice activates one tab', () => {
    const sidebar = useRightSidebarStore();
    const first = sidebar.openTab('expertSession', { expertName: 'architect' });
    const second = sidebar.openTab('expertSession', { expertName: 'architect' });
    const other = sidebar.openTab('expertSession', { expertName: 'reviewer' });

    expect(second).toBe(first);
    expect(other).not.toBe(first);
    expect(sidebar.tabs.filter(tab => tab.kind === 'expertSession')).toHaveLength(2);
    expect(sidebar.activeTabId).toBe(other);
  });
});

describe('专家团界面契约（ET-U04/U05/U07/U09/U10）', () => {
  it('ET-U04 deleting an expert asks first; cancel keeps it, accept removes it', async () => {
    const experts = useExpertRegistryStore();
    await experts.loadAll();
    const removeSpy = vi.spyOn(experts, 'remove');
    const wrapper = mount(ExpertEditPanel, {
      props: { payload: { expertName: 'frontend-expert' } },
      global: { stubs: globalStubs }
    });
    await flushPromises();

    await wrapper.get('[data-test="expert-delete"]').trigger('click');
    expect(confirm.require).toHaveBeenCalledTimes(1);
    const opts = confirm.require.mock.calls[0]![0] as { message: string; accept: () => void };
    expect(opts.message).toContain('frontend-expert');
    // The dialog only *registered* the callback: nothing deleted on cancel.
    expect(removeSpy).not.toHaveBeenCalled();
    expect(experts.byName.has('frontend-expert')).toBe(true);

    opts.accept();
    await flushPromises();
    expect(removeSpy).toHaveBeenCalledWith('frontend-expert');
    expect(experts.byName.has('frontend-expert')).toBe(false);
  });

  it('ET-U04 deleting a team asks first; accept is required', async () => {
    const teams = useTeamRegistryStore();
    await teams.loadAll();
    const removeSpy = vi.spyOn(teams, 'remove');
    const wrapper = mount(TeamEditPanel, {
      props: { payload: { teamName: 'web-team' } },
      global: { stubs: globalStubs }
    });
    await flushPromises();

    await wrapper.get('[data-test="team-delete"]').trigger('click');
    expect(confirm.require).toHaveBeenCalledTimes(1);
    const opts = confirm.require.mock.calls[0]![0] as { message: string; accept: () => void };
    expect(opts.message).toContain('web-team');
    expect(removeSpy).not.toHaveBeenCalled();

    opts.accept();
    await flushPromises();
    expect(removeSpy).toHaveBeenCalledWith('web-team');
  });

  it('ET-U05 TeamEditPanel loads the expert roster itself so the member dropdown is filled', async () => {
    const teams = useTeamRegistryStore();
    await teams.loadAll();
    const experts = useExpertRegistryStore();
    expect(experts.experts).toHaveLength(0); // deliberately not preloaded

    const wrapper = mount(TeamEditPanel, {
      props: { payload: { teamName: 'web-team' } },
      global: { stubs: globalStubs }
    });
    await flushPromises();

    expect(experts.experts.length).toBeGreaterThan(0);
    expect(Number(wrapper.get('[data-test="team-form-members"]').attributes('data-count'))).toBeGreaterThan(0);
  });

  it('ET-U07 mock binding shows the demo hint, not the backend-unreachable error', async () => {
    const teams = useTeamRegistryStore();
    await teams.loadAll();
    expect(teams.useMock).toBe(true);

    const wrapper = mount(TeamEditPanel, {
      props: { payload: { teamName: 'web-team' } },
      global: { stubs: globalStubs }
    });
    await flushPromises();
    await wrapper.get('[data-test="team-bind-session"]').setValue('s1');
    await wrapper.get('[data-test="team-bind"]').trigger('click');
    await flushPromises();

    const result = wrapper.get('[data-test="team-bind-result"]').text();
    expect(result).toContain('演示模式不会写入后端');
    expect(result).not.toContain('后端不可达');
  });

  it('ET-U09 expert session orders runs and separates the transcript from the child chat', async () => {
    const meeting = useMeetingStore();
    await meeting.openMeeting('meeting-a');
    meeting.handleFrame({
      event: 'meeting_message_completed',
      sequence: 30,
      speaker_kind: 'agent',
      speaker_id: 'architect',
      speaker_name: '架构专家',
      message_role: 'normal',
      content: '会议里的发言'
    });

    const subs = useSubagentStore();
    subs.allTaskRuns = [
      makeRun('old-run', 'architect', 1_000),
      makeRun('new-run', 'architect', 3_000),
      makeRun('other-run', 'reviewer', 2_000)
    ];
    bridge.getHistory.mockResolvedValue([{ role: 'assistant', content: '子会话回复', timestamp: null }]);

    const wrapper = mount(ExpertSessionPanel, {
      props: { payload: { expertName: 'architect' } },
      global: { stubs: globalStubs }
    });
    await flushPromises();

    const meetingSection = wrapper.get('[data-test="expert-session-meeting"]');
    expect(meetingSection.text()).toContain('会议里的发言');

    const runButtons = wrapper.findAll('[data-test="expert-session-run"]');
    expect(runButtons).toHaveLength(2);
    expect(runButtons[0]!.text()).toContain('new-run');
    expect(runButtons[1]!.text()).toContain('old-run');

    // The first run's chat is loaded on the first paint, and it lives in the
    // work section — never mixed into the meeting transcript.
    expect(bridge.getHistory).toHaveBeenCalledWith('new-run-child');
    expect(wrapper.get('[data-test="expert-session-chat-messages"]').text()).toContain('子会话回复');
    expect(meetingSection.text()).not.toContain('子会话回复');
  });

  it('ET-U10 packaged e2e feature f70 exists', () => {
    expect(existsSync(path.join(process.cwd(), 'e2e/packaged/features/f70-expert-session.mjs'))).toBe(true);
  });
});
