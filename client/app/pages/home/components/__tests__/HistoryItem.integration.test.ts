import { afterEach, describe, it, expect, vi } from 'vitest';
import { mount } from '@vue/test-utils';
import HistoryItem from '@/pages/home/components/HistoryItem.vue';
import type { SessionRecord } from '@/pages/home/type';

const record: SessionRecord = {
  id: 's1',
  title: '第一次对话',
  // Backend compact time (YYYYMMDDHHmmss). The row only renders a relative
  // label; the absolute value stays as a hover tooltip.
  createTime: '20260617104200'
};

const mountItem = (props: Record<string, unknown>) =>
  mount(HistoryItem, {
    props,
    global: { stubs: { Menu: { template: '<div class="mnu"><slot /></div>' } } }
  });

afterEach(() => {
  vi.useRealTimers();
});

describe('HistoryItem.vue — compact single line', () => {
  it('renders the title and a relative time, never the raw session id or absolute label', () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-06-17T10:42:30'));
    const wrapper = mountItem({ historyRecord: record, isActive: false });

    expect(wrapper.text()).toContain('第一次对话');
    expect(wrapper.get('[data-test="session-relative-time"]').text()).toBe('刚刚');
    expect(wrapper.text()).not.toContain('创建时间：');
    expect(wrapper.text()).not.toContain('s1');
  });

  it('uses the activity time when present (the list is sorted by it)', () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-06-17T12:00:00'));
    const wrapper = mountItem({
      historyRecord: { ...record, lastTime: '20260617113000' },
      isActive: false
    });
    expect(wrapper.get('[data-test="session-relative-time"]').text()).toBe('30分钟前');
  });

  it('emits chooseSession with the record id on row click', async () => {
    const wrapper = mountItem({ historyRecord: record, isActive: false });
    await wrapper.get('[data-test="history-item"]').trigger('click');
    expect(wrapper.emitted('chooseSession')).toEqual([['s1']]);
  });

  it('emits contextMenu on right-click and suppresses the native menu', () => {
    const wrapper = mountItem({ historyRecord: record, isActive: false, pinned: false });
    const event = new MouseEvent('contextmenu', { bubbles: true, cancelable: true });
    wrapper.get('[data-test="history-item"]').element.dispatchEvent(event);

    expect(event.defaultPrevented).toBe(true);
    expect(wrapper.emitted('contextMenu')?.[0]?.[1]).toBe('s1');
  });

  it('shows the pin mark only for a pinned row', () => {
    expect(mountItem({ historyRecord: record, isActive: false, pinned: true }).find('.pi-thumbtack').exists()).toBe(
      true
    );
    expect(mountItem({ historyRecord: record, isActive: false, pinned: false }).find('.pi-thumbtack').exists()).toBe(
      false
    );
  });

  it('uses isActive-prop styling for the active session', () => {
    const active = mountItem({ historyRecord: record, isActive: true });
    expect(active.attributes('aria-current')).toBe('page');
    expect(active.classes()).toContain('is-current');
    expect(mountItem({ historyRecord: record, isActive: false }).classes()).not.toContain('is-current');
  });
});

describe('HistoryItem.vue: the branch mark', () => {
  it('marks a forked session and jumps back to its parent', async () => {
    const wrapper = mountItem({
      historyRecord: { ...record, parentSessionId: 'parent-1', parentTitle: '父会话', forkTurnNum: 2 },
      isActive: false
    });

    const badge = wrapper.get('[data-test="session-fork-badge"]');
    expect(badge.attributes('title')).toContain('父会话');
    await badge.trigger('click');
    expect(wrapper.emitted('chooseSession')).toEqual([['parent-1']]);
  });

  it('renders no branch mark for a root session', () => {
    expect(
      mountItem({ historyRecord: record, isActive: false }).find('[data-test="session-fork-badge"]').exists()
    ).toBe(false);
  });
});

/** UI upgrade S5: each session type gets its own icon + metadata badge. */
describe('HistoryItem.vue — session type markers (S5)', () => {
  it('defaults to the chat icon when no type is present', () => {
    const wrapper = mountItem({ historyRecord: record, isActive: false });
    expect(wrapper.get('[data-test="session-type-icon"]').classes()).toContain('pi-comments');
    expect(wrapper.find('[data-test="session-team-badge"]').exists()).toBe(false);
  });

  it('shows the team icon + team name badge', () => {
    const wrapper = mountItem({
      historyRecord: { ...record, type: 'team', teamName: 'web-team' },
      isActive: false
    });
    expect(wrapper.get('[data-test="session-type-icon"]').classes()).toContain('pi-users');
    expect(wrapper.get('[data-test="session-team-badge"]').text()).toBe('web-team');
  });

  it('shows the meeting icon + topic badge', () => {
    const wrapper = mountItem({
      historyRecord: { ...record, type: 'meeting', meetingTopic: '架构评审' },
      isActive: false
    });
    expect(wrapper.get('[data-test="session-type-icon"]').classes()).toContain('pi-video');
    expect(wrapper.get('[data-test="session-meeting-badge"]').text()).toBe('架构评审');
  });

  it('infers type from backend metadata when the type field is absent', () => {
    const meta = record as SessionRecord & { metadata: Record<string, string> };
    const team = mountItem({
      historyRecord: { ...meta, metadata: { team_name: 'legacy-team' } },
      isActive: false
    });
    expect(team.get('[data-test="session-type-icon"]').classes()).toContain('pi-users');
    expect(team.get('[data-test="session-team-badge"]').text()).toBe('legacy-team');

    const meeting = mountItem({
      historyRecord: { ...meta, metadata: { meeting_id: 'm-9' } },
      isActive: false
    });
    expect(meeting.get('[data-test="session-type-icon"]').classes()).toContain('pi-video');
  });
});
