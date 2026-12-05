import { describe, it, expect } from 'vitest';
import { mount } from '@vue/test-utils';
import HistoryItem from '@/pages/home/components/HistoryItem.vue';
import type { SessionRecord } from '@/pages/home/type';

const record: SessionRecord = {
  id: 's1',
  title: '第一次对话',
  // The component formats createTime via formatCompactTimeString, which accepts
  // both the backend's 14-digit compact string (YYYYMMDDHHmmss) and the locally
  // cached placeholder format (YYYY-MM-DD HH:mm).
  createTime: '20260617104200'
};

// PrimeVue Menu is explicitly imported and renders via Teleport, which is
// unreliable under happy-dom; a stub also lets us drive openHeaderMenu safely.
const mountItem = (props: Record<string, unknown>) =>
  mount(HistoryItem, {
    props,
    global: {
      stubs: {
        Menu: {
          template: '<div class="mnu"><slot /></div>',
          methods: { toggle() {} }
        },
        Checkbox: {
          props: ['modelValue'],
          emits: ['update:modelValue'],
          template:
            '<button class="cb" @click="$emit(\'update:modelValue\', [...(modelValue || []), \'s1\'])">CB</button>'
        },
        // Rendered when the row enters inline rename mode (startEdit).
        InputText: { template: '<input class="it" />' }
      }
    }
  });

describe('HistoryItem.vue (integration, backend mocked)', () => {
  it('renders the session title and create time', () => {
    const wrapper = mountItem({ historyRecord: record, isActive: false });
    expect(wrapper.text()).toContain('第一次对话');
    // createTime renders through t('history.createdAt') after formatCompactTimeString:
    // the zh template ("created at: {time}") + dateFormat 'YYYY-MM-DD HH:mm' -> the zh prefix plus 2026-06-17 10:42
    expect(wrapper.text()).toContain('创建时间：');
    expect(wrapper.text()).toContain('2026-06-17 10:42');
  });

  it('renders a locally cached placeholder create time instead of a blank tail', () => {
    // Brand-new empty sessions / side-chat children are cached in IndexedDB with
    // `YYYY-MM-DD HH:mm` before the backend has a message row. They used to show
    // "创建时间：" with nothing after it because the formatter only accepted the
    // 14-digit compact shape.
    const wrapper = mountItem({
      historyRecord: { id: 's-local', title: '空白会话', createTime: '2026-11-29 23:22' },
      isActive: false
    });
    expect(wrapper.text()).toContain('创建时间：2026-11-29 23:22');
  });

  it('emits chooseSession with the record id on click', async () => {
    const wrapper = mountItem({ historyRecord: record, isActive: false });
    // The delete/rename icon (.pi-ellipsis-h) calls @click.stop, so clicking the
    // row body (not the icon) must emit chooseSession.
    await wrapper.find('.p-3').trigger('click');
    const emitted = wrapper.emitted('chooseSession');
    expect(emitted).toBeTruthy();
    expect((emitted as unknown as [string][])[0][0]).toBe('s1');
  });

  it('emits contextMenu on right-click and suppresses the native menu', async () => {
    const wrapper = mountItem({ historyRecord: record, isActive: false, pinned: false });
    const event = new MouseEvent('contextmenu', { bubbles: true, cancelable: true });
    wrapper.find('.p-3').element.dispatchEvent(event);

    expect(event.defaultPrevented).toBe(true);
    const emitted = wrapper.emitted('contextMenu');
    expect(emitted).toBeTruthy();
    expect((emitted as unknown as [MouseEvent, string][])[0][1]).toBe('s1');
  });

  it('shows the pin mark only for a pinned row', () => {
    const pinned = mountItem({ historyRecord: record, isActive: false, pinned: true });
    expect(pinned.find('.pi-thumbtack').exists()).toBe(true);

    const unpinned = mountItem({ historyRecord: record, isActive: false, pinned: false });
    expect(unpinned.find('.pi-thumbtack').exists()).toBe(false);
  });

  it('uses isActive-prop styling for the active session', () => {
    const active = mountItem({ historyRecord: record, isActive: true });
    // Active rows highlight via bg-[#c1d6e5]! (text-theme-main is already in the base class list).
    expect(active.classes()).toContain('bg-[#c1d6e5]!');

    const inactive = mountItem({ historyRecord: record, isActive: false });
    expect(inactive.classes()).not.toContain('bg-[#c1d6e5]!');
  });

  it('forwards defineModel selectedList updates back to the parent', async () => {
    // The Checkbox stub re-emits the whole selected list (plus a sentinel) on
    // click; the component must bubble it up through defineModel.
    const wrapper = mountItem({
      historyRecord: record,
      isActive: false,
      selectedList: ['s0', 's1']
    });
    await wrapper.find('button.cb').trigger('click');
    const updates = wrapper.emitted('update:selectedList') as unknown as string[][][];
    expect(updates).toBeTruthy();
    expect(updates[0][0]).toContain('s1');
  });

  it('never emits chooseSession when the row action icon is clicked', async () => {
    const wrapper = mountItem({ historyRecord: record, isActive: false });
    // .pi-pencil (rename entry) has @click.stop -> enters inline edit, not chooseSession.
    await wrapper.find('.pi-pencil').trigger('click');
    expect(wrapper.emitted('chooseSession')).toBeFalsy();
  });
});

describe('HistoryItem.vue: the branch mark', () => {
  it('marks a forked session and jumps back to its parent', async () => {
    const wrapper = mountItem({
      historyRecord: { ...record, parentSessionId: 'parent-1', parentTitle: '父会话', forkTurnNum: 2 },
      isActive: false
    });

    const badge = wrapper.find('[data-test="session-fork-badge"]');
    expect(badge.exists()).toBe(true);
    expect(badge.attributes('title')).toContain('父会话');

    await badge.trigger('click');

    // The badge must not ALSO select the fork row (click.stop).
    expect(wrapper.emitted('chooseSession')).toEqual([['parent-1']]);
  });

  it('renders no branch mark for a root session', () => {
    const wrapper = mountItem({ historyRecord: record, isActive: false });

    expect(wrapper.find('[data-test="session-fork-badge"]').exists()).toBe(false);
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
