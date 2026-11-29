/**
 * Interface test stubs: meeting expert history rail + per-expert drill-down.
 *
 * `MT-Uxx` ids map to
 * TODO/计划_生产级界面_会议模式专家会话与历史栏_20261129.md.
 * The executable cases pin the frame reducer and derived expert views; the
 * `it.todo` entries name drawer / e2e contracts that still need UI work.
 */
import { existsSync } from 'node:fs';
import path from 'node:path';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { createTestingPinia } from '@pinia/testing';
import { ref } from 'vue';

vi.mock('@/composables/requestApi', () => ({
  fetchApiPayload: vi.fn(async () => {
    throw new Error('backend offline');
  })
}));

vi.hoisted(() => {
  (globalThis as unknown as Record<string, unknown>).definePageMeta = () => {};
});

const holder = vi.hoisted(() => ({
  route: null as null | ReturnType<typeof ref>,
  push: vi.fn(),
  replace: vi.fn()
}));
const confirm = vi.hoisted(() => ({ require: vi.fn() }));
vi.mock('vue-router', () => ({
  useRoute: () => ({
    get params() {
      return (holder.route!.value as { params: Record<string, string> }).params;
    },
    get path() {
      return (holder.route!.value as { path: string }).path;
    },
    get query() {
      return (holder.route!.value as { query: Record<string, string> }).query;
    }
  }),
  useRouter: () => ({ push: holder.push, replace: holder.replace })
}));

import { useMeetingStore } from '@/stores/meeting';
import MeetingPage from '../[id].vue';

const globalStubs = {
  Button: {
    name: 'Button',
    props: ['label', 'icon', 'severity', 'size', 'text', 'disabled'],
    emits: ['click'],
    template: '<button :disabled="disabled" @click="$emit(\'click\')">{{ label }}<slot /></button>'
  },
  InputText: {
    name: 'InputText',
    props: ['modelValue', 'placeholder'],
    emits: ['update:modelValue', 'keyup'],
    template:
      '<input :value="modelValue" :placeholder="placeholder" ' +
      '@input="$emit(\'update:modelValue\', $event.target.value)" ' +
      '@keyup.enter="$emit(\'keyup\', $event)" />'
  }
};

function setRoute(id: string): void {
  holder.route = ref({ params: { id }, path: `/meeting/${id}`, query: {} });
}

beforeEach(() => {
  setActivePinia(createPinia());
  setRoute('meeting-a');
  holder.push.mockReset();
  holder.replace.mockReset();
  confirm.require.mockReset();
  vi.stubGlobal('useConfirm', () => confirm);
  vi.stubGlobal('useRouter', () => ({ push: holder.push, replace: holder.replace }));
});

describe('会议帧归约（MT-U01/U02/U03）', () => {
  it('MT-U01 delta frames keep the real speaker kind and message role', async () => {
    const store = useMeetingStore();
    await store.openMeeting('meeting-a');

    store.handleFrame({
      event: 'meeting_message_delta',
      meeting_id: 'meeting-a',
      sequence: 9,
      speaker_kind: 'host',
      speaker_id: 'host',
      speaker_name: '主持人',
      message_role: 'summary',
      delta: '结论：'
    });

    const msg = store.orderedMessages.find(item => item.sequence === 9);
    expect(msg?.speaker_kind).toBe('host');
    expect(msg?.message_role).toBe('summary');
    expect(msg?.speaker_id).toBe('host');
    expect(msg?.is_partial).toBe(true);
  });

  it('MT-U02 a completed frame with no prior delta still creates the full message', async () => {
    const store = useMeetingStore();
    await store.openMeeting('meeting-a');

    store.handleFrame({
      event: 'meeting_message_completed',
      meeting_id: 'meeting-a',
      sequence: 10,
      speaker_kind: 'host',
      speaker_id: 'host',
      speaker_name: '主持人',
      message_role: 'summary',
      content: '会议总结完整文本'
    });

    const msg = store.orderedMessages.find(item => item.sequence === 10);
    expect(msg).toMatchObject({
      speaker_kind: 'host',
      message_role: 'summary',
      content: '会议总结完整文本',
      is_partial: false
    });
  });

  it('MT-U02 completed text reconciles a partial delta without duplicating it', async () => {
    const store = useMeetingStore();
    await store.openMeeting('meeting-a');

    store.handleFrame({
      event: 'meeting_message_delta',
      sequence: 11,
      speaker_kind: 'agent',
      speaker_id: 'architect',
      speaker_name: '架构专家',
      message_role: 'normal',
      delta: '建议采用'
    });
    store.handleFrame({
      event: 'meeting_message_completed',
      sequence: 11,
      speaker_kind: 'agent',
      speaker_id: 'architect',
      speaker_name: '架构专家',
      message_role: 'normal',
      content: '建议采用分层架构'
    });

    const matches = store.orderedMessages.filter(item => item.sequence === 11);
    expect(matches).toHaveLength(1);
    expect(matches[0]?.content).toBe('建议采用分层架构');
    expect(matches[0]?.is_partial).toBe(false);
  });

  it('MT-U03 the ready snapshot merges idempotently and stays ordered', async () => {
    const store = useMeetingStore();
    await store.openMeeting('meeting-a');

    store.handleFrame({
      event: 'ready',
      meeting_id: 'meeting-a',
      messages: [
        {
          id: 20,
          sequence: 20,
          speaker_kind: 'agent',
          speaker_id: 'reviewer',
          speaker_name: '评审专家',
          message_role: 'normal',
          content: '第二条',
          is_partial: false,
          timestamp: 2
        },
        {
          id: 19,
          sequence: 19,
          speaker_kind: 'agent',
          speaker_id: 'architect',
          speaker_name: '架构专家',
          message_role: 'normal',
          content: '第一条',
          is_partial: false,
          timestamp: 1
        }
      ]
    });
    store.handleFrame({
      event: 'ready',
      meeting_id: 'meeting-a',
      messages: [
        {
          id: 20,
          sequence: 20,
          speaker_kind: 'agent',
          speaker_id: 'reviewer',
          speaker_name: '评审专家',
          message_role: 'normal',
          content: '第二条',
          is_partial: false,
          timestamp: 2
        }
      ]
    });

    expect(store.orderedMessages.filter(item => item.sequence === 20)).toHaveLength(1);
    expect(store.orderedMessages.map(item => item.sequence)).toEqual([1, 2, 19, 20]);
  });
});

describe('专家会话派生视图（MT-U04）', () => {
  it('MT-U04 groups agent messages by speaker_id, ordered by sequence', async () => {
    const store = useMeetingStore();
    await store.openMeeting('meeting-a');
    store.handleFrame({
      event: 'meeting_message_completed',
      sequence: 12,
      speaker_kind: 'agent',
      speaker_id: 'architect',
      speaker_name: '架构专家',
      message_role: 'normal',
      content: '第二轮发言'
    });

    const groups = store.expertMessages;
    expect(groups.map(group => group.speakerId)).toContain('architect');
    const architect = groups.find(group => group.speakerId === 'architect')!;
    expect(architect.messages.map(message => message.sequence)).toEqual([2, 12]);
    expect(architect.messages.every(message => message.speaker_kind === 'agent')).toBe(true);
    expect(groups.some(group => group.speakerId === 'host')).toBe(false);

    expect(store.messagesForSpeaker('architect').map(message => message.sequence)).toEqual([2, 12]);
  });
});

describe('会议页面接线（MT-U07/U08）', () => {
  it('MT-U08 the participant rail shows real experts, not phase ids', async () => {
    setActivePinia(createTestingPinia({ stubActions: false, createSpy: vi.fn }));
    const wrapper = mount(MeetingPage, { global: { stubs: globalStubs } });
    await flushPromises();

    const participants = wrapper.get('[data-test="meeting-participants"]');
    expect(participants.text()).toContain('主持人');
    expect(participants.text()).toContain('架构专家');
    expect(wrapper.get('[data-test="meeting-phases"]').text()).toContain('discussion');
  });

  it('MT-U07 changing the route id clears the old meeting before reopening', async () => {
    setActivePinia(createTestingPinia({ stubActions: false, createSpy: vi.fn }));
    const wrapper = mount(MeetingPage, { global: { stubs: globalStubs } });
    await flushPromises();
    const store = useMeetingStore();
    expect(store.currentMeeting?.id).toBe('meeting-a');

    store.handleFrame({
      event: 'meeting_message_completed',
      sequence: 77,
      speaker_kind: 'host',
      speaker_id: 'host',
      speaker_name: '主持人',
      message_role: 'normal',
      content: '仅属于 A 的消息'
    });
    expect(store.messages.some(message => message.sequence === 77)).toBe(true);

    holder.route!.value = { params: { id: 'meeting-b' }, path: '/meeting/meeting-b', query: {} };
    await flushPromises();

    expect(store.currentMeeting?.id).toBe('meeting-b');
    expect(store.messages.some(message => message.sequence === 77)).toBe(false);
    expect(store.finalSummary).toBe('');
    wrapper.unmount();
  });
});

describe('会议界面下钻与安全（MT-U05/U06/U09/U10/U11）', () => {
  it('MT-U05 clicking an expert opens the drawer and puts ?expert= in the URL', async () => {
    setActivePinia(createTestingPinia({ stubActions: false, createSpy: vi.fn }));
    const wrapper = mount(MeetingPage, { global: { stubs: globalStubs } });
    await flushPromises();

    await wrapper.get('[data-test="meeting-expert-architect"]').trigger('click');
    await flushPromises();

    expect(wrapper.find('[data-test="expert-session-drawer"]').exists()).toBe(true);
    expect(holder.replace).toHaveBeenCalledWith({ query: { expert: 'architect' } });

    await wrapper.get('[data-test="expert-session-close"]').trigger('click');
    await flushPromises();
    expect(wrapper.find('[data-test="expert-session-drawer"]').exists()).toBe(false);
    expect(holder.replace).toHaveBeenLastCalledWith({ query: {} });
  });

  it('MT-U06 the drawer shows meeting turns and the linked child-session area', async () => {
    setActivePinia(createTestingPinia({ stubActions: false, createSpy: vi.fn }));
    const wrapper = mount(MeetingPage, { global: { stubs: globalStubs } });
    await flushPromises();

    await wrapper.get('[data-test="meeting-expert-architect"]').trigger('click');
    await flushPromises();

    const drawer = wrapper.get('[data-test="expert-session-drawer"]');
    expect(drawer.find('[data-test="expert-session-meeting-message"]').exists()).toBe(true);
    expect(drawer.find('[data-test="expert-session-work"]').exists()).toBe(true);
  });

  it('MT-U09 confirm-end asks first; cancelling leaves the meeting open', async () => {
    setActivePinia(createTestingPinia({ stubActions: false, createSpy: vi.fn }));
    const wrapper = mount(MeetingPage, { global: { stubs: globalStubs } });
    await flushPromises();
    const store = useMeetingStore();
    confirm.require.mockImplementation(() => {});

    await wrapper.get('[data-test="meeting-confirm-end"]').trigger('click');
    await flushPromises();

    expect(confirm.require).toHaveBeenCalledTimes(1);
    expect(store.currentMeeting?.status).toBe('in_progress');
  });

  it('MT-U10 a demo/live mode badge is always visible', async () => {
    setActivePinia(createTestingPinia({ stubActions: false, createSpy: vi.fn }));
    const wrapper = mount(MeetingPage, { global: { stubs: globalStubs } });
    await flushPromises();

    expect(wrapper.find('[data-test="meeting-mode-badge"]').exists()).toBe(true);
    expect(wrapper.get('[data-test="meeting-mode-badge"]').text()).toContain('演示数据');
  });

  it('MT-U11 packaged e2e feature exists', () => {
    expect(existsSync(path.join(process.cwd(), 'e2e/packaged/features/f69-meeting-expert-session.mjs'))).toBe(true);
  });
});
