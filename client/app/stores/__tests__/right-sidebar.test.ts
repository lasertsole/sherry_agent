import { describe, it, expect, beforeEach } from 'vitest';
import { setActivePinia } from 'pinia';
import { createTestingPinia } from '@pinia/testing';
import {
  PANEL_GROUPS,
  RECENT_CLOSED_LIMIT,
  RIGHT_SIDEBAR_DEFAULT_WIDTH,
  RIGHT_SIDEBAR_MAX_WIDTH_RATIO,
  RIGHT_SIDEBAR_MIN_WIDTH,
  RIGHT_SIDEBAR_WIDE_PANEL_WIDTH,
  clampSidebarWidth,
  groupOfKind,
  type RightSidebarPanelKind,
  type RightSidebarTab,
  useRightSidebarStore
} from '../right-sidebar';

describe('stores/right-sidebar', () => {
  beforeEach(() => {
    setActivePinia(createTestingPinia({ stubActions: false }));
  });

  it('starts collapsed with no tabs', () => {
    const store = useRightSidebarStore();
    expect(store.collapsed).toBe(true);
    expect(store.tabs).toEqual([]);
    expect(store.activeTabId).toBeNull();
  });

  it('toggleMaximized() flips the mode and expands a collapsed panel', () => {
    const store = useRightSidebarStore();
    store.collapsed = true;

    store.toggleMaximized();
    expect(store.maximized).toBe(true);
    expect(store.collapsed).toBe(false);

    store.toggleMaximized();
    expect(store.maximized).toBe(false);
    // Collapse is NOT restored: the toggle only ever expands, mirroring its
    // sibling controls (a user who collapsed first keeps the panel visible).
    expect(store.collapsed).toBe(false);
  });

  it('openTab() adds, activates and expands', () => {
    const store = useRightSidebarStore();

    const id = store.openTab('logs');

    expect(store.tabs.map(t => t.kind)).toEqual(['logs']);
    expect(store.activeTabId).toBe(id);
    expect(store.collapsed).toBe(false);
  });

  it('files every tab under a group scope and shows the tab s group on open', () => {
    const store = useRightSidebarStore();

    // Every settings/runtime tool is a GLOBAL tab; the things read from the
    // active session (its preset, a file of its project directory) are session
    // tabs, and the strip starts on Global.
    expect(store.activeScope).toBe('global');
    const logs = store.openTab('logs');
    expect(store.tabs.find(tab => tab.id === logs)?.scope).toBe('global');
    expect(store.tabsInScope('global').map(tab => tab.kind)).toEqual(['logs']);
    expect(store.openTab('fileViewer', { path: 'src/main.py' })).not.toBe(logs);
    expect(store.tabs.find(tab => tab.kind === 'fileViewer')?.scope).toBe('session');
    expect(store.activeScope).toBe('session');
    store.setActiveScope('global');

    store.setActiveScope('session');
    expect(store.activeScope).toBe('session');
    expect(store.tabsInScope('session').map(tab => tab.kind)).toEqual(['fileViewer']);

    // Opening a tab jumps to its own group (and so does activating a closed one).
    const preset = store.openTab('sessionPreset');
    expect(store.activeScope).toBe('session');
    expect(store.tabsInScope('session').map(tab => tab.kind)).toEqual(['fileViewer', 'sessionPreset']);

    // The toolbox panels are session-scoped as well (the terminal's cwd IS the
    // session's project directory) and dedupe by kind.
    const browser = store.openTab('browser', { instance: 'browser#1' });
    expect(store.tabs.find(tab => tab.id === browser)?.scope).toBe('session');
    // Same instance → the same tab; a NEW instance key → a twin (the toolbox
    // opens one browser / terminal per click).
    expect(store.openTab('browser', { instance: 'browser#1' })).toBe(browser);
    const secondBrowser = store.openTab('browser', { instance: 'browser#2' });
    expect(secondBrowser).not.toBe(browser);
    expect(store.tabs.filter(tab => tab.kind === 'browser')).toHaveLength(2);
    const terminal = store.openTab('terminal', { instance: 'terminal#1' });
    expect(store.tabs.find(tab => tab.id === terminal)?.scope).toBe('session');
    expect(store.openTab('terminal', { instance: 'terminal#1' })).toBe(terminal);

    // The context viewer is session-scoped too, and every click (any figure in
    // any bubble) lands in ONE instance: no payload, so the kind dedupes.
    const viewer = store.openTab('contextViewer');
    expect(store.tabs.find(tab => tab.id === viewer)?.scope).toBe('session');
    expect(store.openTab('contextViewer')).toBe(viewer);

    // A side chat is one tab per side session: the initial quote is content,
    // not identity, while a second session gets its own tab.
    const side = store.openTab('sideChat', { sessionId: 'side-1', quote: 'first' });
    expect(store.tabs.find(tab => tab.id === side)?.scope).toBe('session');
    expect(store.openTab('sideChat', { sessionId: 'side-1', quote: 'second' })).toBe(side);
    expect(store.openTab('sideChat', { sessionId: 'side-2' })).not.toBe(side);

    store.setActiveScope('global');
    store.activateTab(preset);
    expect(store.activeScope).toBe('session');

    // Closing the session tab falls back to its left neighbour — which stays in
    // the SESSION group, whatever kind it is (the group has grown over time:
    // file viewer, context viewer, browser, terminal).
    store.closeTab(preset);
    expect(store.tabs.find(tab => tab.id === store.activeTabId)?.scope).toBe('session');
    expect(store.activeScope).toBe('session');

    // Closing the session tabs one by one walks the whole group before landing
    // back on the global one.
    while (store.tabs.find(tab => tab.id === store.activeTabId)?.scope === 'session') {
      store.closeTab(store.activeTabId!);
    }
    expect(store.activeTabId).toBe(logs);
    expect(store.activeScope).toBe('global');
  });

  it('keeps session tabs isolated per session while global tabs are shared', () => {
    const store = useRightSidebarStore();

    store.setActiveSession('s1');
    const fileA = store.openTab('fileViewer', { path: 'src/a.ts' });
    const contextA = store.openTab('contextViewer');
    expect(store.tabsInScope('session').map(tab => tab.id)).toEqual([fileA, contextA]);
    expect(store.activeTabId).toBe(contextA);

    // A brand-new session starts with NO session tab on screen, even though
    // the previous session's tabs are still retained.
    store.setActiveSession('s2');
    expect(store.tabsInScope('session')).toEqual([]);
    expect(store.activeTabId).toBeNull();

    const presetB = store.openTab('sessionPreset');
    expect(store.tabsInScope('session').map(tab => tab.id)).toEqual([presetB]);

    // The same file opened in two sessions is two tabs, not one shared tab.
    store.setActiveSession('s1');
    const fileAAgain = store.openTab('fileViewer', { path: 'src/a.ts' });
    expect(fileAAgain).toBe(fileA);
    store.setActiveSession('s2');
    const fileB = store.openTab('fileViewer', { path: 'src/a.ts' });
    expect(fileB).not.toBe(fileA);

    // Global tabs are shared: switching sessions leaves the active global tab
    // alive and every session sees it.
    const logs = store.openTab('logs');
    expect(store.activeScope).toBe('global');
    store.setActiveSession('s1');
    expect(store.activeTabId).toBe(logs);
    expect(store.tabsInScope('global').map(tab => tab.id)).toEqual([logs]);

    // Returning to the session group (both the scope pill and the functional
    // group) restores that session's own last tab.
    store.activeGroup = 'session';
    store.setActiveScope('session');
    expect(store.activeTabId).toBe(fileA);
    store.setActiveSession('s2');
    expect(store.activeTabId).toBe(fileB);

    // Deleting a session drops its tabs and remembered active tab.
    store.forgetSession('s2');
    expect(store.tabs.some(tab => tab.id === presetB || tab.id === fileB)).toBe(false);
    expect(store.tabsInScope('session')).toEqual([]);
  });

  it('registers the trajectory viewer as a deduped session tab', () => {
    const store = useRightSidebarStore();

    store.setActiveSession('s1');
    const first = store.openTab('trajectory');

    expect(store.tabs.find(tab => tab.id === first)?.scope).toBe('session');
    expect(store.openTab('trajectory')).toBe(first);
    expect(store.activeScope).toBe('session');

    store.setActiveSession('s2');
    expect(store.tabsInScope('session')).toEqual([]);
  });

  it('openTab() reuses an existing tab of the same kind instead of duplicating it', () => {
    // The menu must never stack a second System Config next to the open one — the
    // click belongs to the tab that already exists.
    const store = useRightSidebarStore();

    const logs = store.openTab('logs');
    store.openTab('stats');
    const again = store.openTab('logs');

    expect(again).toBe(logs);
    expect(store.tabs.map(t => t.kind)).toEqual(['logs', 'stats']);
    expect(store.activeTabId).toBe(logs);
  });

  it('moveTab() reorders only within the tab own functional group', () => {
    const store = useRightSidebarStore();
    const logs = store.openTab('logs');
    const stats = store.openTab('stats');
    const context = store.openTab('contextViewer');
    const preset = store.openTab('sessionPreset');

    store.moveTab(stats, -1);
    expect(store.tabs.map(t => t.id)).toEqual([stats, logs, context, preset]);

    store.moveTab(context, 1);
    expect(store.tabs.map(t => t.id)).toEqual([stats, logs, preset, context]);

    // Boundary moves are no-ops (no wrap-around).
    store.moveTab(stats, -1);
    store.moveTab(context, 1);
    expect(store.tabs.map(t => t.id)).toEqual([stats, logs, preset, context]);
  });

  it('openTab() re-expands and re-widens when it reuses a tab', () => {
    const store = useRightSidebarStore();
    // The widened width is still clamped to the viewport (happy-dom's window).
    const wide = clampSidebarWidth(RIGHT_SIDEBAR_WIDE_PANEL_WIDTH);
    const first = store.openTab('systemConfig');
    expect(store.width).toBe(wide);

    store.toggle();
    expect(store.collapsed).toBe(true);
    store.setWidth(RIGHT_SIDEBAR_MIN_WIDTH, 2000);

    expect(store.openTab('systemConfig')).toBe(first);
    expect(store.tabs).toHaveLength(1);
    expect(store.collapsed).toBe(false);
    expect(store.width).toBe(wide);
  });

  it('openTab() carries a per-instance payload (two file tabs, two paths)', () => {
    const store = useRightSidebarStore();

    const first = store.openTab('fileViewer', { path: 'src/main.py' });
    const second = store.openTab('fileViewer', { path: 'README.md' });

    const tabs = store.tabs.filter(t => t.kind === 'fileViewer');
    expect(tabs.map(t => t.payload?.path)).toEqual(['src/main.py', 'README.md']);
    expect(first).not.toBe(second);
    expect(store.tabs.find(t => t.id === second)?.payload?.path).toBe('README.md');
  });

  it('openTab() reuses the same file tab (same path is the same tab)', () => {
    const store = useRightSidebarStore();

    const first = store.openTab('fileViewer', { path: 'src/main.py' });
    store.openTab('fileViewer', { path: 'README.md' });

    expect(store.openTab('fileViewer', { path: 'src/main.py' })).toBe(first);
    expect(store.tabs).toHaveLength(2);
    expect(store.activeTabId).toBe(first);
  });

  it('activateTab() switches to an open tab only', () => {
    const store = useRightSidebarStore();
    const logs = store.openTab('logs');
    store.openTab('stats');

    store.activateTab(logs);
    expect(store.activeTabId).toBe(logs);

    store.activateTab('missing');
    expect(store.activeTabId).toBe(logs);
  });

  it('closeTab() activates the right neighbour, else the left one', () => {
    const store = useRightSidebarStore();
    const first = store.openTab('logs');
    const second = store.openTab('stats');
    const third = store.openTab('memory');

    store.activateTab(second);
    store.closeTab(second);
    expect(store.activeTabId).toBe(third);

    store.closeTab(third);
    expect(store.activeTabId).toBe(first);

    store.closeTab(first);
    expect(store.activeTabId).toBeNull();
    expect(store.tabs).toEqual([]);
  });

  it('closeTab() keeps the active tab when another one closes', () => {
    const store = useRightSidebarStore();
    const first = store.openTab('logs');
    const second = store.openTab('stats');

    store.closeTab(first);

    expect(store.activeTabId).toBe(second);
  });

  it('clampSidebarWidth() keeps the panel inside its band', () => {
    // Both ends are proportional: 280px floor, 65% of the viewport ceiling.
    expect(clampSidebarWidth(50, 2000)).toBe(RIGHT_SIDEBAR_MIN_WIDTH);
    expect(clampSidebarWidth(5000, 2000)).toBe(1300);
    expect(clampSidebarWidth(500, 2000)).toBe(500);
    // Narrow viewport: the 65% viewport cap wins over the fixed maximum
    // (ZCode's side-pane ceiling; it used to be 55%).
    expect(clampSidebarWidth(700, 800)).toBe(520);
    // A viewport so narrow that 65% falls below the minimum yields the floor
    // (the cap never goes under it): a panel wider than the window helps nobody,
    // and the auto-collapse is closing this column there anyway.
    expect(clampSidebarWidth(400, 400)).toBe(RIGHT_SIDEBAR_MIN_WIDTH);
  });

  it('clampSidebarWidth() stops a drag where the shell can still lay out', () => {
    // 1280px window, 280 left column + 448 conversation floor reserved: 552 is
    // the widest the panel may be, well under the 65% (832) ratio cap.
    expect(clampSidebarWidth(900, 1280, 280 + 448)).toBe(552);
    // Without a reservation only the 65% ratio applies: 832 at 1280px.
    expect(clampSidebarWidth(900, 1280)).toBe(832);
    // The floor still wins on a window too narrow for it.
    expect(clampSidebarWidth(900, 700, 280 + 320)).toBe(RIGHT_SIDEBAR_MIN_WIDTH);
  });

  it('a large display can give the panel more than the old 760px maximum', () => {
    // 2560px: 65% would be 1664, the reserved rule (left 280 + 896 floor) leaves
    // 1384 — more than the pixel cap this used to have, i.e. the ceiling scales.
    expect(clampSidebarWidth(5000, 2560, 280 + 896)).toBe(1384);
    expect(RIGHT_SIDEBAR_MAX_WIDTH_RATIO).toBe(0.65);
  });

  it('setWidth() clamps every drag step and defaults to a comfortable width', () => {
    const store = useRightSidebarStore();
    expect(store.width).toBe(RIGHT_SIDEBAR_DEFAULT_WIDTH);

    store.setWidth(100, 2000);
    expect(store.width).toBe(RIGHT_SIDEBAR_MIN_WIDTH);

    store.setWidth(9999, 2000);
    expect(store.width).toBe(1300);

    store.setWidth(512, 2000);
    expect(store.width).toBe(512);
  });

  it('fitToViewport() pulls a saved width back inside a shrunken window', () => {
    const store = useRightSidebarStore();

    // 700 fits a 2000px window, but not an 800px one (65% cap = 520).
    store.setWidth(700, 2000);
    expect(store.width).toBe(700);

    store.fitToViewport(800);
    expect(store.width).toBe(520);

    // No-op while the width still fits.
    store.setWidth(400, 2000);
    store.fitToViewport(2000);
    expect(store.width).toBe(400);
  });

  it('toggle() flips the collapse flag; expand() only opens', () => {
    const store = useRightSidebarStore();

    store.toggle();
    expect(store.collapsed).toBe(false);
    store.toggle();
    expect(store.collapsed).toBe(true);

    store.expand();
    expect(store.collapsed).toBe(false);
    store.expand();
    expect(store.collapsed).toBe(false);
  });

  it('remembers a closed side chat per parent session and reopens it without prefill', () => {
    const store = useRightSidebarStore();
    const tab: RightSidebarTab = {
      id: 'sideChat-1',
      kind: 'sideChat',
      scope: 'session',
      payload: {
        sessionId: 'child',
        parentSessionId: 'parent',
        quote: 'quoted text',
        source: 'AI'
      }
    };

    store.rememberClosed(tab, 'parent');

    expect(store.recentClosedFor('session', 'parent')).toHaveLength(1);
    expect(store.recentClosedFor('session', 'other')).toEqual([]);
    expect(store.recentClosedFor('global', 'parent')).toEqual([]);

    const entry = store.recentClosedFor('session', 'parent')[0];
    const reopenedId = store.reopenClosed(entry);
    const reopened = store.tabs.find(candidate => candidate.id === reopenedId);

    expect(reopened?.kind).toBe('sideChat');
    expect(reopened?.payload).toMatchObject({
      sessionId: 'child',
      parentSessionId: 'parent',
      prefillQuote: false
    });
    // Reopened tabs leave the recent list.
    expect(store.recentClosedFor('session', 'parent')).toEqual([]);
  });

  it('dedupes a re-closed tab, orders newest first and forgets deleted sessions', () => {
    const store = useRightSidebarStore();
    const sideChat: RightSidebarTab = {
      id: 'sideChat-1',
      kind: 'sideChat',
      scope: 'session',
      payload: { sessionId: 'child', parentSessionId: 'parent' }
    };
    const file: RightSidebarTab = {
      id: 'fileViewer-1',
      kind: 'fileViewer',
      scope: 'session',
      payload: { path: 'src/a.ts' }
    };

    store.rememberClosed(sideChat, 'parent');
    store.rememberClosed(sideChat, 'parent');
    store.rememberClosed(file, 'parent');

    expect(store.recentClosedFor('session', 'parent').map(entry => entry.kind)).toEqual(['fileViewer', 'sideChat']);

    // Deleting the parent removes both its own entries and its side chats.
    store.forgetSession('parent');
    expect(store.recentClosedFor('session', 'parent')).toEqual([]);
  });

  it('lists global recent tabs for every session', () => {
    const store = useRightSidebarStore();
    const tab: RightSidebarTab = { id: 'logs-1', kind: 'logs', scope: 'global' };

    store.rememberClosed(tab, 'parent');

    expect(store.recentClosedFor('global', 'parent')).toHaveLength(1);
    expect(store.recentClosedFor('global', 'someone-else')).toHaveLength(1);
    expect(store.recentClosedFor('session', 'parent')).toEqual([]);
  });

  it('keeps only the newest 10 pages per session and 10 global pages', () => {
    const store = useRightSidebarStore();

    for (let index = 0; index < RECENT_CLOSED_LIMIT + 2; index += 1) {
      store.rememberClosed(
        {
          id: `fileViewer-${index}`,
          kind: 'fileViewer',
          scope: 'session',
          payload: { path: `src/file-${index}.ts` }
        },
        'parent'
      );
    }

    const sessionEntries = store.recentClosedFor('session', 'parent');
    expect(sessionEntries).toHaveLength(RECENT_CLOSED_LIMIT);
    expect(sessionEntries[0].payload?.path).toBe(`src/file-${RECENT_CLOSED_LIMIT + 1}.ts`);
    expect(sessionEntries.at(-1)?.payload?.path).toBe('src/file-2.ts');
    // Other sessions never see this session's history.
    expect(store.recentClosedFor('session', 'other')).toEqual([]);

    const globalKinds: RightSidebarPanelKind[] = [
      'logs',
      'stats',
      'knowledgeGraph',
      'skills',
      'systemConfig',
      'persona',
      'memory',
      'heartbeat',
      'cron',
      'extend',
      'webSearch',
      'account',
      'expertEdit'
    ];
    globalKinds.forEach((kind, index) => {
      store.rememberClosed({ id: `global-${index}`, kind, scope: 'global' }, 'parent');
    });

    const globalEntries = store.recentClosedFor('global', 'other-session');
    expect(globalEntries).toHaveLength(RECENT_CLOSED_LIMIT);
    expect(globalEntries[0].kind).toBe(globalKinds.at(-1));
    expect(globalEntries.map(entry => entry.kind)).not.toContain('logs');
  });
});

/** UI upgrade S6: functional panel groups + cross-group search. */
describe('stores/right-sidebar: panel groups (S6)', () => {
  beforeEach(() => {
    setActivePinia(createTestingPinia({ stubActions: false }));
  });

  it('PANEL_GROUPS covers every panel kind exactly once', () => {
    const allKinds = Object.values(PANEL_GROUPS).flatMap(def => def.kinds);
    const unique = new Set(allKinds);
    expect(unique.size).toBe(allKinds.length);
    // The S2 editor plus every pre-existing kind must be classified.
    expect(unique).toContain('expertEdit');
    expect(unique).toContain('sideChat');
    expect(unique).toContain('systemConfig');
  });

  it('groupOfKind maps known kinds and falls back to config', () => {
    expect(groupOfKind('sideChat')).toBe('session');
    expect(groupOfKind('browser')).toBe('tools');
    expect(groupOfKind('systemConfig')).toBe('config');
    // An unclassified kind degrades to config instead of throwing (kill criteria).
    expect(groupOfKind('unknown-kind' as RightSidebarPanelKind)).toBe('config');
  });

  it('openTab auto-switches to the panel functional group', () => {
    const store = useRightSidebarStore();
    store.openTab('browser'); // tools
    expect(store.activeGroup).toBe('tools');
    store.openTab('systemConfig'); // config
    expect(store.activeGroup).toBe('config');
    store.openTab('sideChat'); // session
    expect(store.activeGroup).toBe('session');
  });

  it('groupTabs returns only the active group AND the active scope', () => {
    const store = useRightSidebarStore();
    store.setActiveSession('s1');
    store.openTab('sideChat', { parentSessionId: 's1' }); // session group / session scope
    store.openTab('browser'); // tools group / session scope
    store.openTab('webSearch'); // tools group / global scope
    store.openTab('logs'); // config group / global scope

    store.activeScope = 'session';
    store.activeGroup = 'session';
    expect(store.groupTabs.map(tab => tab.kind)).toEqual(['sideChat']);

    store.activeGroup = 'tools';
    // The global web-search tab must NOT leak into "This session".
    expect(store.groupTabs.map(tab => tab.kind)).toEqual(['browser']);

    store.activeScope = 'global';
    expect(store.groupTabs.map(tab => tab.kind)).toEqual(['webSearch']);

    store.activeGroup = 'config';
    expect(store.groupTabs.map(tab => tab.kind)).toEqual(['logs']);
    // Hidden tabs stay in the store, only the strip filter changes.
    expect(store.tabs).toHaveLength(4);
  });

  it('setActiveScope and setActiveGroup keep the selection inside both filters', () => {
    const store = useRightSidebarStore();
    store.setActiveSession('s1');
    const browserId = store.openTab('browser'); // session / tools
    const webSearchId = store.openTab('webSearch'); // global / tools
    store.activeGroup = 'tools';

    store.setActiveScope('global');
    expect(store.activeTabId).toBe(webSearchId);
    store.setActiveScope('session');
    expect(store.activeTabId).toBe(browserId);

    store.setActiveGroup('config');
    // No config tab exists in the session scope, so nothing is selected.
    expect(store.activeTabId).toBeNull();
    expect(store.activeGroup).toBe('config');
  });

  it('searchPanels matches localized labels across all groups', () => {
    const store = useRightSidebarStore();
    const labels: Record<string, string> = {
      'rightSidebar.browser': '浏览器 / Browser',
      'rightSidebar.logs': '日志查看 / Logs',
      'rightSidebar.systemConfig': '系统配置 / Config'
    };
    const t = (key: string) => labels[key] ?? 'zzz';
    expect(store.searchPanels('browser', t).some(r => r.kind === 'browser' && r.group === 'tools')).toBe(true);
    expect(store.searchPanels('日志', t).some(r => r.kind === 'logs' && r.group === 'config')).toBe(true);
    expect(store.searchPanels('zzzz', t)).toEqual([]);
    expect(store.searchPanels('', t)).toEqual([]);
  });
});
