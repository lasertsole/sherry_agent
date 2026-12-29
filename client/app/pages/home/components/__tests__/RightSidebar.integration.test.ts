import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { nextTick, reactive, ref } from 'vue';
import RightSidebar from '@/pages/home/components/RightSidebar.vue';
import { RIGHT_SIDEBAR_PANEL_MIN_HEIGHT, RIGHT_SIDEBAR_PANEL_MIN_WIDTH } from '@/stores/right-sidebar';
import { middleMinWidth } from '@/common/layout';
import { TITLEBAR_HEIGHT } from '@/common/titlebar';

// The store is a Nuxt auto-import: shadow it with a real-shaped double so the
// strip's rendering and the tab actions can be asserted directly. `reactive`
// auto-unwraps the nested refs exactly like a Pinia store does, so the
// component reads `store.tabs` as an array while the test mutates the refs.
let sidebarApi: {
  collapsed: boolean;
  tabs: Array<{ id: string; kind: string; scope: 'session' | 'global' }>;
  activeTabId: string | null;
  activeScope: 'session' | 'global';
  width: number;
  maximized: boolean;
  toggle: ReturnType<typeof vi.fn>;
  toggleMaximized: ReturnType<typeof vi.fn>;
  expand: ReturnType<typeof vi.fn>;
  setWidth: ReturnType<typeof vi.fn>;
  fitToViewport: ReturnType<typeof vi.fn>;
  openTab: ReturnType<typeof vi.fn>;
  tabsInScope: (scope: 'session' | 'global') => Array<{ id: string; kind: string; scope: string }>;
  setActiveScope: (scope: 'session' | 'global') => void;
  activateTab: ReturnType<typeof vi.fn>;
  moveTab: ReturnType<typeof vi.fn>;
  closeTab: ReturnType<typeof vi.fn>;
  recentClosedFor: (
    scope: 'session' | 'global',
    sessionId: string
  ) => Array<{
    key: string;
    kind: string;
    scope: string;
    payload?: Record<string, unknown>;
    sessionId: string;
    closedAt: number;
  }>;
  reopenClosed: ReturnType<typeof vi.fn>;
};

const VIEWPORT_WIDTH = 1280;
// The drag / fit ceiling reserves the other columns: the left-store stub's
// width (360, see the shared setup) plus the conversation's max(320px, 35%).
const RESERVED_WIDTH = 360 + middleMinWidth(VIEWPORT_WIDTH);

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal('innerWidth', VIEWPORT_WIDTH);
  sidebarApi = reactive({
    collapsed: ref(true),
    tabs: ref<Array<{ id: string; kind: string; scope: 'session' | 'global' }>>([]),
    activeTabId: ref<string | null>(null),
    activeScope: ref<'session' | 'global'>('global'),
    width: ref(420),
    maximized: ref(false),
    toggle: vi.fn(),
    toggleMaximized: vi.fn(() => {
      sidebarApi.maximized = !sidebarApi.maximized;
    }),
    expand: vi.fn(),
    setWidth: vi.fn(),
    fitToViewport: vi.fn(),
    openTab: vi.fn(),
    tabsInScope: scope => sidebarApi.tabs.filter(tab => tab.scope === scope),
    setActiveScope: vi.fn(scope => {
      sidebarApi.activeScope = scope;
    }),
    activateTab: vi.fn(),
    moveTab: vi.fn(),
    closeTab: vi.fn(),
    recentClosedFor: () => [],
    reopenClosed: vi.fn()
  }) as typeof sidebarApi;
  vi.stubGlobal('useRightSidebarStore', () => sidebarApi);
});

afterEach(() => {
  vi.useRealTimers();
});

// Panels are lazily imported: stub all three modules so the strip can be tested
// without mounting the heavy log/statistics bodies.
vi.mock('@/pages/home/components/LogsPanel.vue', () => ({
  __esModule: true,
  default: { name: 'LogsPanelStub', template: '<div data-test="logs-panel">logs</div>' }
}));
vi.mock('@/pages/home/components/StatsPanel.vue', () => ({
  __esModule: true,
  default: { name: 'StatsPanelStub', template: '<div data-test="stats-panel">stats</div>' }
}));
vi.mock('@/pages/home/components/KnowledgeGraphPanel.vue', () => ({
  __esModule: true,
  default: { name: 'KgPanelStub', template: '<div data-test="kg-panel">kg</div>' }
}));
vi.mock('@/pages/home/components/SkillsPanel.vue', () => ({
  __esModule: true,
  default: { name: 'SkillsPanelStub', emits: ['saved'], template: '<div data-test="skills-panel">skills</div>' }
}));
vi.mock('@/pages/home/components/ConfigPanel.vue', () => ({
  __esModule: true,
  default: { name: 'ConfigPanelStub', emits: ['saved'], template: '<div data-test="config-panel">config</div>' }
}));
vi.mock('@/pages/home/components/PersonaPanel.vue', () => ({
  __esModule: true,
  default: { name: 'PersonaPanelStub', emits: ['saved'], template: '<div data-test="persona-panel">persona</div>' }
}));
vi.mock('@/pages/home/components/SessionPresetPanel.vue', () => ({
  __esModule: true,
  default: { name: 'SessionPresetPanelStub', template: '<div data-test="session-preset-panel">preset</div>' }
}));
vi.mock('@/pages/home/components/MemoryPanel.vue', () => ({
  __esModule: true,
  default: { name: 'MemoryPanelStub', emits: ['saved'], template: '<div data-test="memory-panel">memory</div>' }
}));
vi.mock('@/pages/home/components/HeartbeatPanel.vue', () => ({
  __esModule: true,
  default: {
    name: 'HeartbeatPanelStub',
    emits: ['saved'],
    template: '<div data-test="heartbeat-panel">heartbeat</div>'
  }
}));
vi.mock('@/pages/home/components/CronPanel.vue', () => ({
  __esModule: true,
  default: { name: 'CronPanelStub', emits: ['saved'], template: '<div data-test="cron-panel">cron</div>' }
}));
vi.mock('@/pages/home/components/ExtendPanel.vue', () => ({
  __esModule: true,
  default: { name: 'ExtendPanelStub', emits: ['saved'], template: '<div data-test="extend-panel">extend</div>' }
}));
vi.mock('@/pages/home/components/BrowserPanel.vue', () => ({
  __esModule: true,
  default: { name: 'BrowserPanelStub', template: '<div data-test="browser-panel">browser</div>' }
}));
vi.mock('@/pages/home/components/TerminalPanel.vue', () => ({
  __esModule: true,
  default: { name: 'TerminalPanelStub', template: '<div data-test="terminal-panel">terminal</div>' }
}));

const stubs = {
  Button: {
    name: 'Button',
    props: ['icon', 'title', 'ariaLabel', 'variant', 'size'],
    emits: ['click'],
    template: '<button class="btn" :title="title" @click="$emit(\'click\', $event)"><i :class="icon"></i></button>'
  }
};

function mountSidebar() {
  return mount(RightSidebar, { global: { stubs } });
}

describe('RightSidebar.vue (integration, store mocked)', () => {
  it('renders the collapsed shell with no body at all', () => {
    const wrapper = mountSidebar();

    expect(wrapper.find('aside').classes()).toContain('w-0');
    // Nothing of the body is rendered while retracted — that is what closes the
    // panel's live streams.
    expect(wrapper.text()).toBe('');
    expect(wrapper.find('aside [role="separator"]').exists()).toBe(false);
  });

  it('expands to the store width (inline style, drag-resizable)', () => {
    sidebarApi.collapsed = false;
    sidebarApi.width = 512;
    const wrapper = mountSidebar();

    expect(wrapper.find('aside').attributes('style')).toContain('width: 512px');
    // The body keeps the expanded width too, so the shell animation clips it
    // instead of squeezing its contents.
    expect(wrapper.find('aside > div:last-child').attributes('style')).toContain('width: 512px');
    // Collapsed renders no inline width at all (the w-0 class rules).
    sidebarApi.collapsed = true;
    const collapsedWrapper = mountSidebar();
    expect(collapsedWrapper.find('aside').attributes('style')).toBeUndefined();
  });

  it('adds the float share to the rendered width and drops the resize grip', () => {
    sidebarApi.collapsed = false;
    sidebarApi.width = 420;
    const wrapper = mount(RightSidebar, { props: { extraWidth: 100 }, global: { stubs } });

    // The share is presentation-only: the store keeps 420, the DOM shows 520.
    expect(wrapper.find('aside').attributes('style')).toContain('width: 520px');
    expect(wrapper.find('aside > div:last-child').attributes('style')).toContain('width: 520px');
    expect(sidebarApi.width).toBe(420);
    // A drag would move a width the user cannot see, so the grip is gone.
    expect(wrapper.find('[role="separator"]').exists()).toBe(false);
  });

  it('keeps the body mounted through the collapse animation, then drops it', async () => {
    sidebarApi.collapsed = false;
    sidebarApi.tabs = [{ id: 'logs-1', kind: 'logs', scope: 'global' }];
    sidebarApi.activeTabId = 'logs-1';
    const wrapper = mountSidebar();
    await flushPromises();
    expect(wrapper.find('[data-test="logs-panel"]').exists()).toBe(true);

    sidebarApi.collapsed = true;
    await nextTick();
    // Mid-animation: the shell is already w-0 but the body is still there to
    // slide out with it.
    expect(wrapper.find('aside').classes()).toContain('w-0');
    expect(wrapper.find('[data-test="logs-panel"]').exists()).toBe(true);

    vi.advanceTimersByTime(400);
    await nextTick();
    expect(wrapper.find('[data-test="logs-panel"]').exists()).toBe(false);
  });

  it('renders one strip button per tab and activates on click', async () => {
    sidebarApi.collapsed = false;
    sidebarApi.tabs = [
      { id: 'logs-1', kind: 'logs', scope: 'global' },
      { id: 'stats-1', kind: 'stats', scope: 'global' }
    ];
    sidebarApi.activeTabId = 'logs-1';
    const wrapper = mountSidebar();

    const stripButtons = wrapper.findAll('button.group');
    expect(stripButtons.map(b => b.text())).toEqual(['日志查看', '统计']);
    // The active tab is highlighted; the panel is an async component, so let it resolve.
    expect(stripButtons[0]!.classes()).toContain('text-theme-main');
    await flushPromises();
    expect(wrapper.find('[data-test="logs-panel"]').exists()).toBe(true);
    expect(wrapper.find('[data-test="stats-panel"]').exists()).toBe(false);

    await stripButtons[1]!.trigger('click');
    expect(sidebarApi.activateTab).toHaveBeenCalledWith('stats-1');
  });

  it('numbers twin tabs so two browsers are told apart', async () => {
    sidebarApi.collapsed = false;
    sidebarApi.tabs = [
      { id: 'browser-1', kind: 'browser', scope: 'session', payload: { instance: 'browser#1' } },
      { id: 'browser-2', kind: 'browser', scope: 'session', payload: { instance: 'browser#2' } },
      { id: 'terminal-1', kind: 'terminal', scope: 'session', payload: { instance: 'terminal#1' } }
    ];
    sidebarApi.activeTabId = 'browser-1';
    // The strip renders the ACTIVE group, and these are session tabs.
    sidebarApi.activeScope = 'session';
    const wrapper = mountSidebar();

    // Two tabs of one kind read `Browser 1` / `Browser 2` ("Browser 1" / "Browser 2"); a lone tab keeps the
    // plain name (no pointless suffix).
    expect(wrapper.findAll('button.group').map(b => b.text())).toEqual(['浏览器 1', '浏览器 2', '终端']);
  });

  it('splits the strip into 当前会话 / 全局 group tabs', async () => {
    sidebarApi.collapsed = false;
    sidebarApi.tabs = [
      { id: 'sessionPreset-1', kind: 'sessionPreset', scope: 'session' },
      { id: 'logs-1', kind: 'logs', scope: 'global' }
    ];
    sidebarApi.activeTabId = 'logs-1';
    const wrapper = mountSidebar();
    await flushPromises();

    // Global is the default group: the pre-existing tools are unchanged by grouping.
    const scopeTabs = wrapper.findAll('[data-test^="scope-tab-"]');
    expect(scopeTabs.map(tab => tab.attributes('data-test'))).toEqual(['scope-tab-session', 'scope-tab-global']);
    // Pills: the active group carries the filled capsule, both animate the swap
    // (happy-dom computes no stylesheet, so this is the class contract).
    expect(scopeTabs[1]!.classes()).toContain('bg-white');
    expect(scopeTabs[1]!.classes()).toContain('rounded-full');
    expect(scopeTabs[0]!.classes()).not.toContain('bg-white');
    for (const tab of scopeTabs) {
      expect(tab.classes()).toContain('transition-all');
      expect(tab.classes()).toContain('duration-300');
    }
    // Only the active group's tabs render.
    expect(wrapper.text()).toContain('日志查看');
    expect(wrapper.text()).not.toContain('会话设置');

    await wrapper.get('[data-test="scope-tab-session"]').trigger('click');
    await flushPromises();
    expect(sidebarApi.setActiveScope).toHaveBeenCalledWith('session');
    expect(wrapper.text()).toContain('会话设置');
    expect(wrapper.text()).not.toContain('日志查看');

    // An empty group says so instead of showing nothing at all.
    sidebarApi.tabs = [{ id: 'logs-1', kind: 'logs', scope: 'global' }];
    await nextTick();
    expect(wrapper.get('[data-test="scope-empty"]').exists()).toBe(true);
  });

  it('switches the mounted panel with the active tab', async () => {
    sidebarApi.collapsed = false;
    sidebarApi.tabs = [
      { id: 'logs-1', kind: 'logs', scope: 'global' },
      { id: 'stats-1', kind: 'stats', scope: 'global' }
    ];
    sidebarApi.activeTabId = 'stats-1';
    const wrapper = mountSidebar();

    await flushPromises();
    expect(wrapper.find('[data-test="stats-panel"]').exists()).toBe(true);
    expect(wrapper.find('[data-test="logs-panel"]').exists()).toBe(false);
  });

  it.each([
    { kind: 'sessionPreset', scope: 'session', panel: 'session-preset-panel' },
    { kind: 'persona', scope: 'global', panel: 'persona-panel' }
  ] as const)('keeps the $kind tab docked next to the chat, not full-screen', async ({ kind, scope, panel }) => {
    sidebarApi.collapsed = false;
    sidebarApi.activeScope = scope;
    sidebarApi.tabs = [{ id: `${kind}-1`, kind, scope }];
    sidebarApi.activeTabId = `${kind}-1`;
    const wrapper = mountSidebar();
    await flushPromises();

    expect(wrapper.find(`[data-test="${panel}"]`).exists()).toBe(true);
    // Docked column: the wide overlay attribute is absent and the width drag
    // handle is available, exactly like the other toolbar tabs.
    expect(wrapper.get('aside').attributes('data-wide')).toBe('false');
    expect(wrapper.find('[role="separator"]').exists()).toBe(true);
    expect(wrapper.get('aside').attributes('style')).toContain('420px');

    // The strip's maximize button is still the explicit full-screen path.
    await wrapper.get('[data-test="sidebar-maximize"]').trigger('click');
    expect(sidebarApi.toggleMaximized).toHaveBeenCalledTimes(1);
  });

  it('emits close-tab from its × without activating it', async () => {
    sidebarApi.collapsed = false;
    sidebarApi.tabs = [{ id: 'logs-1', kind: 'logs', scope: 'global' }];
    sidebarApi.activeTabId = 'logs-1';
    const wrapper = mountSidebar();

    await wrapper.find('button.group i.pi-times').trigger('click');

    const emitted = wrapper.emitted('close-tab') ?? [];
    expect(emitted).toHaveLength(1);
    expect(emitted[0]?.[0]).toMatchObject({ id: 'logs-1', kind: 'logs' });
    expect(sidebarApi.activateTab).not.toHaveBeenCalled();
  });

  it('gives every tab the SAME width band and fades long titles instead of truncating', () => {
    sidebarApi.collapsed = false;
    sidebarApi.tabs = [
      { id: 'logs-1', kind: 'logs', scope: 'global' },
      { id: 'stats-1', kind: 'stats', scope: 'global' }
    ];
    sidebarApi.activeTabId = 'logs-1';
    const wrapper = mountSidebar();

    const tabs = wrapper.findAll('button.group');
    expect(tabs.length).toBe(2);
    for (const tab of tabs) {
      const classes = tab.classes().join(' ');
      // Equal-width model: a 156px basis with a 60px floor, and no `shrink-0`
      // (which is what used to make a tab keep its width and scroll instead).
      expect(classes).toContain('flex-[1_1_9.75rem]');
      expect(classes).toContain('min-w-15');
      expect(classes).toContain('max-w-39');
      expect(classes).not.toContain('shrink-0');
      // The title is the flexible item and fades at its right edge.
      const title = tab.find('span');
      expect(title.classes()).toContain('min-w-0');
      expect(title.attributes('style')).toContain('mask-image');
      expect(title.classes().join(' ')).not.toContain('truncate');
    }
  });

  it('shows the close × for the active tab and only on hover for the others', () => {
    sidebarApi.collapsed = false;
    sidebarApi.tabs = [
      { id: 'logs-1', kind: 'logs', scope: 'global' },
      { id: 'stats-1', kind: 'stats', scope: 'global' }
    ];
    sidebarApi.activeTabId = 'logs-1';
    const wrapper = mountSidebar();

    const activeX = wrapper.get('[data-test="tab-close-logs"]');
    const idleX = wrapper.get('[data-test="tab-close-stats"]');
    expect(activeX.classes()).toContain('opacity-100');
    expect(idleX.classes()).toContain('opacity-0');
    expect(idleX.classes()).toContain('group-hover:opacity-60');
  });

  it('measures the strip overflow from its floor width and shows the fade masks', async () => {
    sidebarApi.collapsed = false;
    sidebarApi.tabs = [
      { id: 'logs-1', kind: 'logs', scope: 'global' },
      { id: 'stats-1', kind: 'stats', scope: 'global' },
      { id: 'cron-1', kind: 'cron', scope: 'global' }
    ];
    sidebarApi.activeTabId = 'logs-1';
    const wrapper = mountSidebar();
    const viewport = wrapper.get('[data-test="tabs-viewport"]');

    // happy-dom reports a zero-width scroller: give it a real box, then let the
    // resize listener re-measure (the composable coalesces into a frame).
    Object.defineProperty(viewport.element, 'clientWidth', { value: 200, configurable: true });
    Object.defineProperty(viewport.element, 'scrollWidth', { value: 320, configurable: true });
    Object.defineProperty(viewport.element, 'scrollLeft', { value: 0, configurable: true, writable: true });
    window.dispatchEvent(new Event('resize'));
    vi.advanceTimersByTime(50);
    await nextTick();

    // 3 tabs at their 60px floor + 2 gaps = 188 <= 200: no overflow.
    expect(viewport.attributes('data-overflowing')).toBe('false');
    expect(wrapper.find('[data-test="tabs-mask-right"]').exists()).toBe(false);

    Object.defineProperty(viewport.element, 'clientWidth', { value: 120, configurable: true });
    window.dispatchEvent(new Event('resize'));
    vi.advanceTimersByTime(50);
    await nextTick();

    // 188 > 120: the strip scrolls, and the right side is cut off.
    expect(viewport.attributes('data-overflowing')).toBe('true');
    expect(wrapper.find('[data-test="tabs-mask-right"]').exists()).toBe(true);
    expect(wrapper.find('[data-test="tabs-mask-left"]').exists()).toBe(false);

    // Scrolled to the end: the cut-off side flips.
    (viewport.element as HTMLElement).scrollLeft = 200;
    viewport.element.dispatchEvent(new Event('scroll'));
    vi.advanceTimersByTime(50);
    await nextTick();
    expect(wrapper.find('[data-test="tabs-mask-left"]').exists()).toBe(true);
    expect(wrapper.find('[data-test="tabs-mask-right"]').exists()).toBe(false);
  });

  it('maximizes to the window below the title bar from the button LEFT of the group pills', async () => {
    sidebarApi.collapsed = false;
    sidebarApi.tabs = [{ id: 't1', kind: 'stats', scope: 'global' }];
    const wrapper = mount(RightSidebar);
    await nextTick();

    // Placement: the button precedes the pills inside the strip row.
    const strip = wrapper.get('[data-test="scope-tabs"]');
    const button = wrapper.get('[data-test="sidebar-maximize"]');
    expect(button.element.compareDocumentPosition(strip.element) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

    await button.trigger('click');
    expect(sidebarApi.toggleMaximized).toHaveBeenCalledTimes(1);
    await nextTick();

    // Maximized: a fixed overlay that stops at the bottom/left/right window
    // edges (the top is the title bar's, set below) without the drag handle.
    const aside = wrapper.get('aside');
    expect(aside.classes()).toContain('fixed');
    expect(aside.classes()).toContain('left-0');
    expect(aside.classes()).toContain('right-0');
    expect(aside.classes()).toContain('bottom-0');
    // `inset-0` would cover the title bar (and its window controls).
    expect(aside.classes()).not.toContain('inset-0');
    // The Web build has no custom bar: the overlay starts at the window top.
    expect(aside.attributes('style') ?? '').toContain('top: 0px');
    expect(aside.attributes('style') ?? '').toContain('width: 100%');
    expect(wrapper.find('[role="separator"]').exists()).toBe(false);
    // The body fills the overlay rather than the stored width.
    expect(wrapper.find('[data-test="scope-tabs"]').exists()).toBe(true);

    // The same button restores the previous layout.
    await button.trigger('click');
    await nextTick();
    expect(sidebarApi.maximized).toBe(false);
    expect(wrapper.get('aside').classes()).not.toContain('fixed');
    expect(wrapper.get('aside').attributes('style') ?? '').toContain('width: 420px');
    expect(wrapper.find('[role="separator"]').exists()).toBe(true);
  });

  it('starts the maximized overlay below the desktop title bar', async () => {
    sidebarApi.collapsed = false;
    sidebarApi.tabs = [{ id: 't1', kind: 'stats', scope: 'global' }];
    (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__ = {};
    try {
      const wrapper = mount(RightSidebar);
      sidebarApi.maximized = true;
      await nextTick();

      const aside = wrapper.get('aside');
      expect(aside.classes()).toEqual(expect.arrayContaining(['fixed', 'left-0', 'right-0', 'bottom-0']));
      expect(aside.attributes('style') ?? '').toContain(`top: ${TITLEBAR_HEIGHT}px`);
      // No `h-full`: with top+bottom pinned, a 100% height would push the
      // overlay 36px past the bottom edge.
      expect(aside.attributes('style') ?? '').toContain('height: auto');
    } finally {
      delete (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__;
    }
  });

  it('carries no add / collapse controls: both live in the top toolbar', () => {
    sidebarApi.collapsed = false;
    sidebarApi.tabs = [{ id: 'logs-1', kind: 'logs', scope: 'global' }];
    sidebarApi.activeTabId = 'logs-1';
    const wrapper = mountSidebar();

    expect(wrapper.find('i.pi-plus').exists()).toBe(false);
    expect(wrapper.find('i.pi-angle-double-right').exists()).toBe(false);
    // The empty state points at those two entries instead of a local + button.
    sidebarApi.tabs = [];
    sidebarApi.activeTabId = null;
    expect(mountSidebar().text()).toContain('从菜单或工具栏添加');
  });

  it('labels every tool tab from the same kind vocabulary', async () => {
    sidebarApi.collapsed = false;
    sidebarApi.tabs = [
      { id: 'skills-1', kind: 'skills', scope: 'global' },
      { id: 'systemConfig-1', kind: 'systemConfig', scope: 'global' },
      { id: 'cron-1', kind: 'cron', scope: 'global' }
    ];
    sidebarApi.activeTabId = 'skills-1';
    const wrapper = mountSidebar();

    expect(wrapper.findAll('button.group').map(b => b.text())).toEqual(['技能', '系统配置', '定时任务']);
    await flushPromises();
    expect(wrapper.find('[data-test="skills-panel"]').exists()).toBe(true);
  });

  it('relays a panel save to the shell', async () => {
    sidebarApi.collapsed = false;
    sidebarApi.tabs = [{ id: 'systemConfig-1', kind: 'systemConfig', scope: 'global' }];
    sidebarApi.activeTabId = 'systemConfig-1';
    const wrapper = mountSidebar();
    await flushPromises();

    // The shell re-reads the session's character snapshot on this event.
    wrapper.findComponent({ name: 'ConfigPanelStub' }).vm.$emit('saved');
    expect(wrapper.emitted('saved')).toHaveLength(1);
  });

  it('renders the knowledge-graph panel for its tab', async () => {
    sidebarApi.collapsed = false;
    sidebarApi.tabs = [{ id: 'kg-1', kind: 'knowledgeGraph', scope: 'global' }];
    sidebarApi.activeTabId = 'kg-1';
    const wrapper = mountSidebar();

    await flushPromises();
    expect(wrapper.find('[data-test="kg-panel"]').exists()).toBe(true);
  });

  it('scrolls the panel body on both axes below the panel minimum size', async () => {
    sidebarApi.collapsed = false;
    sidebarApi.tabs = [{ id: 'stats-1', kind: 'stats', scope: 'global' }];
    sidebarApi.activeTabId = 'stats-1';
    const wrapper = mountSidebar();

    await flushPromises();
    const body = wrapper.find('[data-test="stats-panel"]').element.parentElement!;
    expect(body.className).toContain('overflow-auto');
    const style = wrapper.find('[data-test="stats-panel"]').attributes('style')!;
    expect(style).toContain(`min-width: ${RIGHT_SIDEBAR_PANEL_MIN_WIDTH}px`);
    expect(style).toContain(`min-height: ${RIGHT_SIDEBAR_PANEL_MIN_HEIGHT}px`);
  });

  it('marks the edge as draggable so the affordance is visible', () => {
    sidebarApi.collapsed = false;
    const wrapper = mountSidebar();

    const handle = wrapper.find('[role="separator"]');
    // A bare edge reads as a border: the grip pill, the resize cursor and the
    // tooltip are what tell the user the panel can be dragged.
    expect(handle.classes()).toContain('cursor-col-resize');
    expect(handle.attributes('title')).toBe('拖动调整宽度');
    const grip = handle.find('span');
    expect(grip.exists()).toBe(true);
    expect(grip.classes()).toContain('bg-gray-400/70');
    expect(grip.classes()).toContain('group-hover:bg-gray-400');
  });

  it('widens while the handle is dragged left and stops on pointerup', async () => {
    sidebarApi.collapsed = false;
    const wrapper = mountSidebar();
    const handle = wrapper.find('[role="separator"]');
    expect(handle.exists()).toBe(true);

    // The panel is right-anchored: dragging left (dx < 0) widens it. The clamp
    // sees the live viewport so the drag can never outgrow the window.
    await handle.trigger('pointerdown', { clientX: 800 });
    window.dispatchEvent(new MouseEvent('pointermove', { clientX: 700 }));
    expect(sidebarApi.setWidth).toHaveBeenLastCalledWith(520, VIEWPORT_WIDTH, RESERVED_WIDTH);

    // While dragging the grip highlights (mode-independent grey: the theme
    // accent is white in dark mode and vanished over a light panel).
    expect(handle.find('span').classes()).toContain('bg-gray-500');

    window.dispatchEvent(new MouseEvent('pointerup'));
    sidebarApi.setWidth.mockClear();
    window.dispatchEvent(new MouseEvent('pointermove', { clientX: 400 }));
    expect(sidebarApi.setWidth).not.toHaveBeenCalled();
  });

  it('re-clamps the stored width when the window is resized', async () => {
    sidebarApi.collapsed = false;
    sidebarApi.width = 700;
    mountSidebar();

    window.dispatchEvent(new Event('resize'));

    expect(sidebarApi.fitToViewport).toHaveBeenCalledWith(VIEWPORT_WIDTH, RESERVED_WIDTH);
  });

  it('opens the recent-tabs menu with both groups and restores a closed side chat', async () => {
    sidebarApi.collapsed = false;
    const entry = {
      key: 'sideChat|session|child',
      kind: 'sideChat',
      scope: 'session',
      payload: {
        sessionId: 'child',
        parentSessionId: 'parent',
        quote: 'quoted line'
      },
      sessionId: 'parent',
      closedAt: 1
    };
    const recentClosedFor = vi.fn((scope: 'session' | 'global') => (scope === 'session' ? [entry] : []));
    sidebarApi.recentClosedFor = recentClosedFor;

    const wrapper = mount(RightSidebar, {
      props: { sessionId: 'parent' },
      global: { stubs }
    });
    await nextTick();

    const toggle = wrapper.get('[data-test="recent-closed-toggle"]');
    // The arrow is the LEFTMOST control: it precedes the maximize button, the
    // group pills and the tab list.
    const following = (other: Element) =>
      Boolean(toggle.element.compareDocumentPosition(other) & Node.DOCUMENT_POSITION_FOLLOWING);
    expect(following(wrapper.get('[data-test="sidebar-maximize"]').element)).toBe(true);
    expect(following(wrapper.get('[data-test="scope-tabs"]').element)).toBe(true);
    expect(following(wrapper.get('.overflow-x-auto').element)).toBe(true);

    await toggle.trigger('click');
    await nextTick();
    await flushPromises();

    expect(wrapper.find('[data-test="recent-closed-menu"]').exists()).toBe(true);
    expect(wrapper.find('[data-test="recent-closed-scope-session"]').exists()).toBe(true);
    expect(wrapper.find('[data-test="recent-closed-scope-global"]').exists()).toBe(true);
    expect(recentClosedFor).toHaveBeenCalledWith('session', 'parent');

    const restored = wrapper.get('[data-test="recent-closed-entry"]');
    expect(restored.text()).toContain('quoted line');
    await restored.trigger('click');

    expect(sidebarApi.reopenClosed).toHaveBeenCalledWith(entry);
  });
});
