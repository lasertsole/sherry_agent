/**
 * Session sidebar: view mode (workspace/timeline), expand/collapse all, sort.
 *
 * Mounts the real panel with the backend and Dexie reads mocked; the PrimeVue
 * stubs are the shared set so the new SelectButton controls resolve.
 */
import 'fake-indexeddb/auto';

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createPinia, setActivePinia } from 'pinia';
import { flushPromises, mount } from '@vue/test-utils';
import EdgeScrollbar from '../EdgeScrollbar.vue';
import SessionListPanel from '../SessionListPanel.vue';
import { useProjectDirectoryStore } from '@/stores/project-directory';
import { primevueStub } from '../../../__tests__/primevue-stub';
import { emit } from '~/composables/mitt';

const rows = vi.hoisted(() => [
  // a: old but most recently active; b: newest creation, older activity;
  // c: middle creation, oldest activity.
  { id: 'a', title: 'A', createTime: '20260101090000', lastTime: '20260105090000' },
  { id: 'b', title: 'B', createTime: '20260103090000', lastTime: '20260104090000' },
  { id: 'c', title: 'C', createTime: '20260102090000', lastTime: '20260102090000' }
]);

const sessionListSpy = vi.hoisted(() => ({ getSessionList: vi.fn() }));
vi.mock('@/composables/messages', async importOriginal => ({
  ...(await importOriginal<Record<string, unknown>>()),
  // Auto-imported by the panel; resolve to the fixture synchronously.
  getSessionList: (...args: unknown[]) => {
    sessionListSpy.getSessionList(...args);
    return Promise.resolve(rows);
  }
}));
vi.mock('@/composables/bridge/session', () => ({
  listSideChatLinks: async () => [],
  listSideChatChildren: async () => []
}));
vi.mock('@/pages/home/components/session-character', () => ({
  ensureSessionCharacter: vi.fn()
}));
const placeholderCache = vi.hoisted(() => ({
  rows: [] as Array<{ id: string; title: string; createTime: string; updatedAt: number; projectDir?: string }>
}));
vi.mock('@/composables/db', async importOriginal => ({
  ...(await importOriginal<Record<string, unknown>>()),
  readCachedSessionMetaList: async () => placeholderCache.rows,
  readSessionTitleOverrides: async () => new Map<string, string>()
}));

// Menu popup stub: renders the sort entries only while opened; toggle() flips
// it, mirroring PrimeVue Menu's popup surface (same stub as the model picker's).
const MenuStub = {
  name: 'Menu',
  props: ['model', 'popup'],
  data: () => ({ opened: false }),
  methods: {
    toggle() {
      this.opened = !this.opened;
    }
  },
  template: `<div v-if="opened" class="menu-stub"><slot name="start" /><button v-for="i in model" :key="i.label" class="opt" @click="i.command()"><i v-if="i.icon" :class="i.icon"></i>{{ i.label }}</button></div>`
};

const stubs = {
  ...primevueStub,
  Menu: MenuStub,
  HistoryItem: {
    name: 'HistoryItem',
    props: ['historyRecord'],
    template: '<div class="hi" :data-sid="historyRecord.id" />'
  },
  ContextMenu: { template: '<div />', methods: { show() {} } }
};

const mountedWrappers: Array<{ unmount: () => void }> = [];

async function mountPanel() {
  const wrapper = mount(SessionListPanel, { global: { stubs } });
  mountedWrappers.push(wrapper);
  await flushPromises();
  return wrapper;
}

beforeEach(() => {
  localStorage.clear();
  setActivePinia(createPinia());
  sessionListSpy.getSessionList.mockClear();
  placeholderCache.rows = [];
});

afterEach(() => {
  while (mountedWrappers.length) mountedWrappers.pop()?.unmount();
});

describe('SessionListPanel view mode', () => {
  it('defaults to the grouped workspace view', async () => {
    const wrapper = await mountPanel();
    expect(wrapper.findAll('[data-test^="session-group-"]')).toHaveLength(1);
    expect(wrapper.get('[data-test="session-group-未分组项目"]').exists()).toBe(true);
  });

  it('timeline mode renders one flat list without group headers', async () => {
    const wrapper = await mountPanel();
    await wrapper.get('[data-test="session-view-mode"] [data-value="timeline"]').trigger('click');

    expect(wrapper.findAll('[data-test^="session-group-"]')).toHaveLength(0);
    expect(wrapper.findAll('.hi').map(item => item.attributes('data-sid'))).toEqual(['a', 'b', 'c']);
    expect(localStorage.getItem('sherry:session-view-mode')).toBe('timeline');
  });

  it('restores the persisted view mode', async () => {
    localStorage.setItem('sherry:session-view-mode', 'timeline');
    const wrapper = await mountPanel();
    expect(wrapper.findAll('[data-test^="session-group-"]')).toHaveLength(0);
  });
});

describe('SessionListPanel collapse all / expand all', () => {
  it('collapses and re-expands every group', async () => {
    const wrapper = await mountPanel();
    const header = () => wrapper.get('[data-test="session-group-未分组项目"]');
    expect(header().attributes('aria-expanded')).toBe('true');

    await wrapper.get('[data-test="session-collapse-all"]').trigger('click');
    expect(header().attributes('aria-expanded')).toBe('false');
    expect(wrapper.findAll('.hi')).toHaveLength(0);

    await wrapper.get('[data-test="session-expand-all"]').trigger('click');
    expect(header().attributes('aria-expanded')).toBe('true');
    expect(wrapper.findAll('.hi')).toHaveLength(3);
    expect(JSON.parse(localStorage.getItem('sherry:session-groups:collapsed') || '[]')).toEqual([]);
  });

  it('hides the group-wide buttons in timeline mode', async () => {
    const wrapper = await mountPanel();
    await wrapper.get('[data-test="session-view-mode"] [data-value="timeline"]').trigger('click');
    expect(wrapper.find('[data-test="session-collapse-all"]').exists()).toBe(false);
    expect(wrapper.find('[data-test="session-expand-all"]').exists()).toBe(false);
  });
});

describe('SessionListPanel sort', () => {
  it('opens a compact dropdown and orders by the chosen timestamp', async () => {
    const wrapper = await mountPanel();
    const rowIds = () => wrapper.findAll('.hi').map(item => item.attributes('data-sid'));
    expect(rowIds()).toEqual(['a', 'b', 'c']);

    // Closed until the sort glyph is clicked: the two-mode SelectButton is gone.
    const trigger = wrapper.get('[data-test="session-sort-by"]');
    expect(trigger.attributes('title')).toBe('排序');
    expect(wrapper.find('.menu-stub').exists()).toBe(false);

    await trigger.trigger('click');
    const options = wrapper.findAll('.menu-stub .opt');
    expect(options).toHaveLength(2);
    // The active mode (updated) carries the check mark.
    expect(options[0]!.find('.pi-check').exists()).toBe(true);
    expect(options[1]!.find('.pi-check').exists()).toBe(false);

    await options[1]!.trigger('click');
    expect(rowIds()).toEqual(['b', 'c', 'a']);
    expect(localStorage.getItem('sherry:session-sort-by')).toBe('created');
  });

  it('restores the persisted sort mode', async () => {
    localStorage.setItem('sherry:session-sort-by', 'created');
    const wrapper = await mountPanel();
    expect(wrapper.findAll('.hi').map(item => item.attributes('data-sid'))).toEqual(['b', 'c', 'a']);
  });
});

describe('SessionListPanel project-dir grouping', () => {
  it('re-pulls the session list when a project binding changes', async () => {
    const wrapper = await mountPanel();
    expect(sessionListSpy.getSessionList).toHaveBeenCalledTimes(1);

    emit('session:project-dir-changed', { sessionId: 'a' });
    await flushPromises();
    expect(sessionListSpy.getSessionList).toHaveBeenCalledTimes(2);

    wrapper.unmount();
    emit('session:project-dir-changed', { sessionId: 'a' });
    await flushPromises();
    expect(sessionListSpy.getSessionList).toHaveBeenCalledTimes(2);
  });

  it('regroups a locally cached empty session when its directory is bound', async () => {
    placeholderCache.rows = [{ id: 'empty', title: 'New chat', createTime: '20260105090000', updatedAt: 1 }];
    const wrapper = await mountPanel();
    expect(wrapper.get('[data-test="session-group-未分组项目"]').exists()).toBe(true);
    expect(wrapper.find('[data-test="session-group-anon"]').exists()).toBe(false);

    useProjectDirectoryStore().bySession = {
      empty: {
        directory: '/work/anon',
        effective: '/work/anon',
        source: 'session',
        pendingDirectory: null,
        error: null
      }
    };
    emit('session:project-dir-changed', { sessionId: 'empty' });
    await flushPromises();

    expect(wrapper.get('[data-test="session-group-anon"]').exists()).toBe(true);
    expect(wrapper.findAll('.hi').map(item => item.attributes('data-sid'))).toContain('empty');
  });

  it('restores the project group from the cached placeholder after a refresh', async () => {
    placeholderCache.rows = [
      {
        id: 'empty',
        title: 'New chat',
        createTime: '20260105090000',
        updatedAt: 1,
        projectDir: '/work/anon'
      }
    ];
    const wrapper = await mountPanel();
    expect(wrapper.get('[data-test="session-group-anon"]').exists()).toBe(true);
    expect(wrapper.findAll('.hi').map(item => item.attributes('data-sid'))).toContain('empty');
  });

  it('bleeds the scroll container to the sidebar resize handle and replaces the native scrollbar', async () => {
    const wrapper = await mountPanel();
    const scroll = wrapper.get('[data-test="session-list-scroll"]');
    // -mr-3 cancels three quarters of the sidebar's px-4 right padding, bringing
    // the custom scrollbar flush against the 4px resize handle; pr-3 keeps row insets.
    expect(scroll.classes()).toContain('-mr-3');
    expect(scroll.classes()).toContain('pr-3');
    expect(scroll.classes()).toContain('overflow-auto');
    // The native WebKitGTK bar draws a 1px trough line that CSS cannot suppress.
    expect(scroll.classes()).toContain('scrollbar-hide');
    // The rail itself only renders when the DOM reports overflow; happy-dom has
    // zero geometry, so assert the custom scrollbar component is wired in.
    expect(wrapper.findComponent(EdgeScrollbar).exists()).toBe(true);
  });

  it('keeps the select-multiple footer compact instead of reserving a tall row', async () => {
    const wrapper = await mountPanel();
    const footer = wrapper.get('[data-test="batch-mode-toggle"]').element.parentElement;
    expect(footer?.classList.contains('h-9')).toBe(true);
    expect(footer?.classList.contains('h-17')).toBe(false);
  });
});
