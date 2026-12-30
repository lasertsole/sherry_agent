import { describe, it, expect, beforeEach, vi } from 'vitest';
import { mount, flushPromises } from '@vue/test-utils';
import { reactive, ref } from 'vue';
import homeIndex from '@/pages/home/index.vue';
import { primevueStub } from './primevue-stub';

// The shared setup shim exposes the UI store as a plain reactive object, but
// Pinia's real storeToRefs only surfaces ref/reactive entries — so
// `settingsMenuOpen` (a primitive) would read as undefined and the nine-grid
// toggle could not be exercised. Mirror the real setup-store shape (refs +
// actions) for this suite.
const uiState = reactive({
  sidebarCollapsed: ref(false),
  settingsMenuOpen: ref(false),
  setTheme: (value: string) => {
    const colorMode = (globalThis as { useColorMode?: () => { preference: string } }).useColorMode?.();
    if (colorMode) colorMode.preference = value;
  },
  toggleSidebar: () => {
    uiState.sidebarCollapsed = !uiState.sidebarCollapsed;
  }
});
vi.stubGlobal('useUiStore', () => uiState);

// Right sidebar (log viewer / statistics tabs): real store shape, spy actions so
// the command wiring can be asserted without rendering the panels.
const rightSidebarState = reactive({
  collapsed: ref(true),
  tabs: ref<Array<{ id: string; kind: string; scope: string }>>([]),
  activeTabId: ref<string | null>(null),
  activeScope: ref('global'),
  width: ref(420),
  setWidth: () => {},
  fitToViewport: () => {},
  toggle: () => {
    rightSidebarState.collapsed = !rightSidebarState.collapsed;
  },
  expand: () => {
    rightSidebarState.collapsed = false;
  },
  openTab: vi.fn((kind: string) => `tab-${kind}`),
  tabsInScope: () => [],
  setActiveSession: vi.fn(),
  setActiveScope: () => {},
  activateTab: () => {},
  closeTab: () => {},
  rememberClosed: vi.fn(),
  recentClosedFor: () => [],
  reopenClosed: vi.fn(() => 'tab-reopened'),
  forgetSession: vi.fn()
});
vi.stubGlobal('useRightSidebarStore', () => rightSidebarState);

// Same worker-starvation guard as home-index.integration.test.ts: mounting the
// shell reaches the log panel's module graph, whose clientLog capture self-feeds
// under happy-dom (no IndexedDB). Keep the real module but never install it.
vi.mock('@/composables/clientLog', async importOriginal => {
  const actual = await importOriginal<typeof import('@/composables/clientLog')>();
  return {
    ...actual,
    installClientLogCapture: () => {}
  };
});

// Dexie has no IndexedDB in happy-dom; neutralize persistence so the fetchApi seed
// stays the only data source (mirrors home-index.integration.test.ts).
vi.mock('@/composables/db', async importOriginal => {
  const actual = await importOriginal<typeof import('@/composables/db')>();
  return {
    ...actual,
    readCachedMessages: async () => [],
    cachedMaxTurnNum: async () => 0,
    cacheMessages: async () => {},
    clearCachedSession: async () => {},
    readCachedCharacter: async () => undefined,
    cacheCharacter: async () => {},
    clearCachedCharacter: async () => {},
    readCachedSessionMetaList: async () => [],
    cacheSessionMeta: async () => {},
    clearCachedSessionMeta: async () => {},
    saveSessionTitleOverride: async () => {},
    readSessionTitleOverrides: async () => new Map<string, string>(),
    clearSessionTitleOverride: async () => {},
    saveDraftTurn: async () => {},
    readDraftTurns: async () => [],
    clearDraftTurn: async () => {},
    clearDraftSession: async () => {}
  };
});

const seededFetchApi = vi.hoisted(() =>
  vi.fn(async (opts?: { url?: string }) =>
    opts?.url === '/sessions' ? [{ session_id: 's1', last_time: '20260617104200', title: '第一次对话' }] : []
  )
);
// The mounted dialogs reach the WS bridges, which import these two directly,
// so the module mock must carry them (see home-index.integration.test.ts).
vi.mock('@/composables/requestApi', () => ({
  fetchApi: seededFetchApi,
  ensureGatewayToken: vi.fn(async () => 'test-token'),
  withGatewayToken: (url: string) => url
}));

function mountHome() {
  return mount(homeIndex, { global: { stubs: primevueStub } });
}

/**
 * Click the top-bar button carrying the given PrimeIcons class.
 * @param wrapper
 * @param icon
 */
async function clickIconButton(wrapper: ReturnType<typeof mountHome>, icon: string) {
  const button = wrapper.findAllComponents({ name: 'Button' }).find(b => b.props('icon') === icon);
  expect(button, `top-bar button ${icon}`).toBeTruthy();
  await button!.trigger('click');
  await flushPromises();
}

describe('home/index.vue toolbar registry (integration, backend mocked)', () => {
  beforeEach(() => {
    seededFetchApi.mockClear();
    rightSidebarState.openTab.mockClear();
    uiState.settingsMenuOpen = false;
    uiState.sidebarCollapsed = false;
  });

  it('opens the notification TAB from the top-bar bell command', async () => {
    const wrapper = mountHome();
    await flushPromises();

    await clickIconButton(wrapper, 'pi pi-bell');

    // The bell routes into the right sidebar's strip (never a dialog).
    expect(rightSidebarState.openTab).toHaveBeenCalledWith('notification');
  });

  it('keeps the bell in the RIGHT cluster (it read as a tool, not a body switch)', async () => {
    const wrapper = mountHome();
    await flushPromises();

    const bellIn = (test: string) =>
      wrapper
        .get(`[data-test="${test}"]`)
        .findAllComponents({ name: 'Button' })
        .some(button => button.props('icon') === 'pi pi-bell');

    expect(bellIn('toolbar-right')).toBe(true);
    expect(bellIn('toolbar-left')).toBe(false);
  });

  it('shows a select-session hint in the 当前会话 menu scope before a session is open', async () => {
    const wrapper = mountHome();
    await flushPromises();

    await wrapper.get('button[title="菜单"]').trigger('click');
    await wrapper.get('[data-test="settings-menu-scope-tab-session"]').trigger('click');
    await flushPromises();

    const empty = wrapper.get('[data-test="settings-menu-session-empty"]');
    expect(empty.text()).toBe('请先选择会话');
    expect(wrapper.find('[data-test="settings-menu-sessionPreset"]').exists()).toBe(false);
    expect(wrapper.find('[data-test="settings-menu-highRiskGuard"]').exists()).toBe(false);
  });

  it('keeps the theme switch out of the toolbar, only in the menu', async () => {
    const wrapper = mountHome();
    await flushPromises();

    const right = wrapper.get('[data-test="toolbar-right"]');
    expect(right.find('.wb-theme').exists()).toBe(false);
    // The interface language left the toolbar for the Menu grid's first entry, so
    // the toolbar carries no app-wide theme or locale control.
    expect(right.find('[data-test="toolbar-locale"]').exists()).toBe(false);
    // The sidebar keeps no copy of the switch either.
    expect(wrapper.get('[data-test="sidebar-title-row"]').find('.wb-theme').exists()).toBe(false);

    await wrapper.get('button[title="菜单"]').trigger('click');
    expect(wrapper.findAll('.wb-themes button')).toHaveLength(3);
  });

  it('adds 当前会话 / 全局 scope tabs below the theme row, with critical session entries under 工作空间', async () => {
    const wrapper = mountHome();
    await flushPromises();
    await flushPromises();
    await wrapper.get('[data-test="history-item"]').trigger('click');
    await flushPromises();

    // The preset role and high-risk guard left the top bar.
    expect(wrapper.find('[data-test="high-risk-guard-button"]').exists()).toBe(false);
    expect(wrapper.findAllComponents({ name: 'Button' }).map(b => b.props('icon'))).not.toContain('pi pi-shield');

    await wrapper.get('button[title="菜单"]').trigger('click');
    await flushPromises();

    const tabs = wrapper.get('[data-test="settings-menu-scope-tabs"]');
    const labels = tabs.findAll('button').map(button => button.text());
    expect(labels).toEqual(['当前会话', '全局']);
    expect(tabs.get('[data-test="settings-menu-scope-tab-global"]').attributes('aria-pressed')).toBe('true');
    expect(tabs.get('[data-test="settings-menu-scope-tab-session"]').attributes('aria-pressed')).toBe('false');

    // Global is the default and keeps the three menu categories.
    expect(wrapper.findAll('.wb-category h3').map(h => h.text())).toEqual(['偏好设置', '工作空间', '活动与用量']);
    expect(wrapper.find('[data-test="settings-menu-systemConfig"]').exists()).toBe(true);

    // Current session shares the Workspace category with the global page; the theme row stays put.
    await tabs.get('[data-test="settings-menu-scope-tab-session"]').trigger('click');
    await flushPromises();
    expect(wrapper.findAll('.wb-category h3').map(h => h.text())).toEqual(['工作空间']);
    expect(wrapper.find('[data-test="settings-menu-sessionPreset"]').exists()).toBe(true);
    expect(wrapper.find('[data-test="settings-menu-highRiskGuard"]').exists()).toBe(true);
    expect(wrapper.find('[data-test="settings-menu-session-empty"]').exists()).toBe(false);
    expect(wrapper.findAll('.wb-themes button')).toHaveLength(3);

    await wrapper.get('[data-test="settings-menu-sessionPreset"]').trigger('click');
    expect(rightSidebarState.openTab).toHaveBeenCalledWith('sessionPreset');
    expect(uiState.settingsMenuOpen).toBe(false);

    await wrapper.get('button[title="菜单"]').trigger('click');
    await flushPromises();
    await wrapper.get('[data-test="settings-menu-scope-tab-session"]').trigger('click');
    await flushPromises();
    await wrapper.get('[data-test="settings-menu-highRiskGuard"]').trigger('click');
    expect(rightSidebarState.openTab).toHaveBeenCalledWith('highRiskGuard', { sessionId: 's1' });
    expect(uiState.settingsMenuOpen).toBe(false);

    // Switching back restores the full global grid.
    await wrapper.get('button[title="菜单"]').trigger('click');
    await flushPromises();
    await wrapper.get('[data-test="settings-menu-scope-tab-global"]').trigger('click');
    await flushPromises();
    expect(wrapper.findAll('.wb-category h3').map(h => h.text())).toEqual(['偏好设置', '工作空间', '活动与用量']);
  });

  it('keeps the log viewer out of the top bar (it is a nine-grid entry)', async () => {
    const wrapper = mountHome();
    await flushPromises();

    const topBarIcons = wrapper.findAllComponents({ name: 'Button' }).map(b => b.props('icon'));
    expect(topBarIcons).not.toContain('pi pi-history');
  });

  it('opens a right-sidebar tab for every nine-grid entry', async () => {
    // Every settings-menu tile, in registry order: icon → panel kind.
    const entries: ReadonlyArray<[string, string]> = [
      ['pi pi-bolt', 'skills'],
      ['pi pi-sitemap', 'knowledgeGraph'],
      ['pi pi-chart-bar', 'stats'],
      ['pi pi-history', 'logs'],
      ['pi pi-sliders-h', 'systemConfig'],
      ['pi pi-user', 'persona'],
      ['pi pi-database', 'memory'],
      ['pi pi-heart', 'heartbeat'],
      ['pi pi-clock', 'cron'],
      ['pi pi-id-card', 'account'],
      ['puzzle-icon', 'extend'],
      ['pi pi-globe', 'webSearch']
    ];
    const wrapper = mountHome();
    await flushPromises();

    for (const [icon, kind] of entries) {
      rightSidebarState.openTab.mockClear();

      await clickIconButton(wrapper, 'pi pi-th-large');
      const entry = wrapper.findAll('.dlg button').find(b => b.attributes('data-test') === 'settings-menu-' + kind);
      expect(entry?.find('svg').exists()).toBe(true);
      expect(entry, `nine-grid entry ${icon}`).toBeTruthy();
      await entry!.trigger('click');
      await flushPromises();

      expect(rightSidebarState.openTab).toHaveBeenCalledWith(kind);
    }
  });
});
