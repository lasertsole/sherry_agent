<template>
  <aside
    class="wb-panel h-full overflow-hidden"
    ref="panelElement"
    :inert="collapsed && !store.maximized"
    @keydown.esc="escapePanel"
    :data-kind="activeKind"
    :data-wide="wide"
    :data-open="!collapsed"
    :class="[
      store.maximized
        ? // `fixed` must REPLACE `relative`: both are the same-specificity
          // position utility, and the sheet's order (relative after fixed) would
          // otherwise keep the panel in flow and leave it at its min width. The
          // overlay starts BELOW the custom title bar instead of covering it.
          'fixed left-0 right-0 bottom-0 z-40 bg-white dark:bg-[#181820]'
        : collapsed
          ? 'relative w-0'
          : // `shrink` lets the column give way when the window is too narrow for
            // every minimum (the left column is `shrink-0` and the conversation
            // has its own 320px floor); the inline width stays the target.
            'relative shrink border-l border-solid border-gray-light min-w-[280px] dark:border-gray-dark',
      dragging ? '' : 'transition-all duration-300'
    ]"
    :style="
      wide && !collapsed && !store.maximized
        ? { top: titlebarInset + 'px' }
        : store.maximized
          ? { top: `${titlebarInset}px`, width: '100%', height: 'auto' }
          : collapsed
            ? undefined
            : { width: `${displayWidth}px` }
    ">
    <!-- Resize handle on the left edge: dragging left widens the panel (it is
         right-anchored); the store clamps every step to the allowed band. The
         grip pill is the affordance — an 8px edge alone reads as a border, so
         the pill, the col-resize cursor and the tooltip say "drag me". Its
         greys are mode-independent: the theme accent resolves to white on a
         dark-mode build, which disappears over a light panel. Hidden while the
         chat column is floated: the extra width is a presentation override, so
         a drag would move a width the user cannot see. -->
    <div
      v-if="!collapsed && !wide && !store.maximized && props.extraWidth <= 0"
      class="group absolute left-0 top-0 h-full w-2 z-10 flex items-center justify-center cursor-col-resize"
      :class="{ 'bg-gray-400/20': dragging }"
      role="separator"
      aria-orientation="vertical"
      :aria-label="t('rightSidebar.resize')"
      :title="t('rightSidebar.resize')"
      @pointerdown="startDrag">
      <span
        class="h-8 w-1 rounded-full transition-colors"
        :class="dragging ? 'bg-gray-500' : 'bg-gray-400/70 group-hover:bg-gray-400'"></span>
    </div>
    <!-- Body keeps the expanded width while the shell animates, so collapsing
         slides it out instead of reflowing; it unmounts once the slide is over
         (a mounted panel holds its live streams open). -->
    <div
      v-if="contentMounted"
      class="flex flex-col h-full"
      :style="store.maximized || wide ? { width: '100%' } : { width: `${displayWidth}px` }">
      <!-- Strip: the group pills (This session / Global — the tabs' scope) are FIXED at the
           left of the single tab row, and the active group's tab list scrolls to
           their right. The row keeps the shared h-15, so all three columns still
           share one header line. Tabs are added from the top toolbar and the
           settings menu. -->
      <div
        class="wb-strip shrink-0 flex items-center gap-2 px-3 h-15 box-border border-b border-solid border-gray-light dark:border-gray-dark">
        <button
          type="button"
          class="wb-panel-back"
          data-test="panel-back"
          :aria-label="t('workbench.back')"
          :title="t('workbench.back')"
          @click="backToChat">
          <WorkbenchIcon name="back" />
        </button>
        <!-- Recently closed tabs: the down arrow is the LEFTMOST control in the
             strip; its menu offers the same two groups (Current session / Global). A closed
             side chat restores in place with its retained history. -->
        <RecentClosedTabsMenu :session-id="sessionId" />
        <!-- Maximize / restore, LEFT of the group pills: the panel fills the whole
             viewport so a wide editor (Model Config, preset, Skills) does not have to be read
             through its narrow column; the same button restores the previous
             layout (nothing else is mutated — the panel becomes a fixed overlay). -->
        <button
          type="button"
          class="shrink-0 flex h-6 w-6 items-center justify-center rounded-md text-gray-500 transition-colors hover:bg-gray-100 hover:text-theme-main dark:text-gray-400 dark:hover:bg-gray-800"
          data-test="sidebar-maximize"
          :title="t(store.maximized ? 'rightSidebar.restore' : 'rightSidebar.maximize')"
          :aria-label="t(store.maximized ? 'rightSidebar.restore' : 'rightSidebar.maximize')"
          :aria-pressed="store.maximized"
          @click="store.toggleMaximized()">
          <i
            :class="store.maximized ? 'pi pi-window-minimize' : 'pi pi-window-maximize'"
            class="text-xs"></i>
        </button>
        <!-- Panel picker: the three functional group buttons and the cross-group
             search share one popover (RecentClosedTabsMenu's pattern). The
             trigger shows the current group, saving ~120px of strip width for
             the tab scroll area on narrow sidebars. -->
        <ToolbarPopover
          ref="panelPickerRef"
          placement="down"
          align="start"
          class="shrink-0">
          <template #trigger="{ toggle }">
            <button
              type="button"
              class="flex h-6 shrink-0 items-center gap-1 rounded-md px-1.5 text-xs text-gray-500 transition-colors hover:bg-gray-100 hover:text-theme-main dark:text-gray-400 dark:hover:bg-gray-800"
              :class="store.activeGroup !== undefined ? 'bg-theme-main/10 font-medium text-theme-main' : ''"
              data-test="panel-picker"
              :title="t('rightSidebar.panelPicker')"
              :aria-label="t('rightSidebar.panelPicker')"
              @click="toggle">
              <i class="pi pi-table text-xs" />
              <span>{{ t(`rightSidebar.group.${store.activeGroup ?? 'session'}`) }}</span>
              <i class="pi pi-chevron-down text-[10px] opacity-60" />
            </button>
          </template>

          <div
            class="w-56"
            data-test="panel-picker-menu">
            <input
              ref="pickerSearchRef"
              v-model="searchQuery"
              type="text"
              class="h-7 w-full rounded-md border border-solid border-gray-200 bg-transparent px-2 text-xs outline-none focus:border-theme-main dark:border-gray-700"
              :placeholder="t('rightSidebar.searchPanel')"
              data-test="panel-search" />
            <!-- A non-blank query replaces the group buttons with cross-group hits. -->
            <div
              v-if="searchResults.length > 0"
              class="mt-1 max-h-48 overflow-y-auto">
              <button
                v-for="result in searchResults"
                :key="result.kind"
                type="button"
                class="flex w-full items-center gap-1 rounded px-2 py-1 text-left text-xs hover:bg-gray-100 dark:hover:bg-gray-700"
                :data-test="`search-result-${result.kind}`"
                @click="
                  selectPanel(result.kind);
                  panelPickerRef?.close();
                ">
                <i
                  :class="PANEL_GROUPS[result.group].icon"
                  class="text-gray-400 dark:text-gray-500" />
                <span class="truncate">{{ result.label }}</span>
              </button>
            </div>
            <div
              v-else
              class="mt-1 flex items-center gap-0.5"
              data-test="panel-groups">
              <button
                v-for="[key, def] in GROUP_ENTRIES"
                :key="key"
                type="button"
                class="flex h-7 flex-1 items-center justify-center gap-1 rounded-md px-1.5 text-xs transition-colors"
                :class="
                  key === store.activeGroup
                    ? 'bg-theme-main/10 font-medium text-theme-main'
                    : 'text-gray-500 hover:bg-gray-100 dark:text-gray-400 dark:hover:bg-gray-800'
                "
                :data-test="`group-${key}`"
                :title="t(`rightSidebar.group.${key}`)"
                @click="
                  setGroup(key);
                  panelPickerRef?.close();
                ">
                <i
                  :class="def.icon"
                  class="text-xs" />
                <span class="truncate">{{ t(`rightSidebar.group.${key}`) }}</span>
              </button>
            </div>
          </div>
        </ToolbarPopover>
        <!-- Tab arrangement: the strip shows one functional group at a time,
             so this popover is the overview of EVERY open tab and the explicit
             reorder control — no drag target has to be discovered. -->
        <ToolbarPopover
          placement="down"
          align="start"
          class="shrink-0">
          <template #trigger="{ toggle }">
            <button
              type="button"
              class="flex h-6 w-6 items-center justify-center rounded-md text-gray-500 transition-colors hover:bg-gray-100 hover:text-theme-main dark:text-gray-400 dark:hover:bg-gray-800"
              data-test="tab-arrange"
              :title="t('rightSidebar.arrangeTabs')"
              :aria-label="t('rightSidebar.arrangeTabs')"
              @click="toggle">
              <i class="pi pi-sort text-xs" />
            </button>
          </template>

          <div
            class="w-72"
            data-test="tab-arrange-menu">
            <p class="m-0 mb-1 text-[11px] text-gray-400 dark:text-gray-500">
              {{ t('rightSidebar.arrangeTabsHint') }}
            </p>
            <div
              v-if="arrangeEntries.length === 0"
              class="px-2 py-2 text-xs text-gray-400 dark:text-gray-500"
              data-test="tab-arrange-empty">
              {{ t('rightSidebar.scopeEmpty') }}
            </div>
            <div
              v-for="entry in arrangeEntries"
              :key="entry.tab.id"
              class="flex items-center gap-1 rounded px-1 py-0.5 hover:bg-gray-100 dark:hover:bg-gray-700"
              :data-test="`arrange-tab-${entry.tab.id}`">
              <button
                type="button"
                class="min-w-0 flex-1 truncate rounded px-1 py-0.5 text-left text-xs"
                :data-test="`arrange-tab-activate-${entry.tab.id}`"
                @click="store.activateTab(entry.tab.id)">
                <span class="mr-1 text-[10px] text-gray-400 dark:text-gray-500">
                  {{ t(`rightSidebar.group.${entry.group}`) }}
                </span>
                <span>{{ tabLabel(entry.tab) }}</span>
              </button>
              <button
                type="button"
                class="flex h-5 w-5 shrink-0 items-center justify-center rounded text-gray-500 hover:bg-gray-200 disabled:opacity-30 dark:hover:bg-gray-600"
                :disabled="!entry.canMoveLeft"
                :aria-label="t('rightSidebar.moveTabLeft')"
                :data-test="`arrange-tab-left-${entry.tab.id}`"
                @click="store.moveTab(entry.tab.id, -1)">
                <i class="pi pi-arrow-left text-[10px]" />
              </button>
              <button
                type="button"
                class="flex h-5 w-5 shrink-0 items-center justify-center rounded text-gray-500 hover:bg-gray-200 disabled:opacity-30 dark:hover:bg-gray-600"
                :disabled="!entry.canMoveRight"
                :aria-label="t('rightSidebar.moveTabRight')"
                :data-test="`arrange-tab-right-${entry.tab.id}`"
                @click="store.moveTab(entry.tab.id, 1)">
                <i class="pi pi-arrow-right text-[10px]" />
              </button>
            </div>
          </div>
        </ToolbarPopover>
        <div
          class="flex shrink-0 items-center gap-0.5 rounded-full border border-solid border-gray-200/80 bg-gray-100/80 p-0.5 dark:border-gray-700/80 dark:bg-gray-800/80"
          data-test="scope-tabs">
          <button
            v-for="scope in SCOPES"
            :key="scope"
            type="button"
            class="h-6 rounded-full px-2.5 text-xs transition-all duration-300"
            :class="
              scope === store.activeScope
                ? 'bg-white font-medium text-theme-main shadow-sm dark:bg-[#2a2a36]'
                : 'text-gray-500 hover:text-theme-main dark:text-gray-400'
            "
            :data-test="`scope-tab-${scope}`"
            @click="store.setActiveScope(scope)">
            {{ t(`rightSidebar.scopes.${scope}`) }}
          </button>
        </div>
        <!-- Tabs are EQUAL width and shrink proportionally: a 156px basis with
             a 60px floor, so a long title never makes a tab wider and a crowded
             strip narrows every tab by the same amount before it starts
             scrolling. The fade masks (absolute, outside the scroller) mark the
             side a scrolled strip is cutting off; the title fades instead of
             ending in an ellipsis. -->
        <div class="relative min-w-0 flex-1">
          <div
            ref="tabsViewport"
            class="flex h-full min-w-0 items-center gap-1 overflow-x-auto"
            :data-overflowing="isOverflowing ? 'true' : 'false'"
            data-test="tabs-viewport">
            <button
              v-for="tab in stripTabs"
              :key="tab.id"
              type="button"
              class="group flex h-7 min-w-15 max-w-39 flex-[1_1_9.75rem] items-center gap-1 overflow-hidden whitespace-nowrap rounded-md px-1.5 pr-2 text-xs transition-colors"
              :class="
                tab.id === store.activeTabId
                  ? 'bg-theme-main/10 text-theme-main'
                  : 'text-gray-500 dark:text-gray-400 hover:bg-gray-100 dark:hover:bg-gray-800'
              "
              :title="tabLabel(tab)"
              :draggable="isDraggableTab(tab)"
              @keydown.delete.prevent="emit('close-tab', tab)"
              :data-test="`tab-${tab.kind}`"
              @click="store.activateTab(tab.id)"
              @dragstart="onTabDragStart($event, tab)">
              <span
                class="min-w-0 flex-1 overflow-hidden whitespace-nowrap"
                :style="TAB_TITLE_MASK"
                >{{ tabLabel(tab) }}</span
              >
              <!-- The close X is always present in the LAYOUT (so the title does
                   not jump on hover) and fades in for the active tab and on
                   hover. -->
              <i
                class="pi pi-times shrink-0 text-[10px] transition-opacity"
                :class="
                  tab.id === store.activeTabId
                    ? 'opacity-100 hover:opacity-60'
                    : 'opacity-0 group-hover:opacity-60 hover:opacity-100'
                "
                :aria-label="t('rightSidebar.closeTab')"
                :data-test="`tab-close-${tab.kind}`"
                @click.stop="emit('close-tab', tab)"></i>
            </button>
            <span
              v-if="stripTabs.length === 0"
              class="text-xs text-gray-400 dark:text-gray-500"
              data-test="scope-empty">
              {{ t('rightSidebar.scopeEmpty') }}
            </span>
          </div>
          <!-- Fade masks: pointer-events-none, anchored to the WRAPPER (inside
               the scroller they would scroll away with the content). -->
          <div
            v-if="showLeftMask"
            class="pointer-events-none absolute inset-y-0 left-0 z-10 w-4 bg-gradient-to-r from-white to-transparent dark:from-[#181820]"
            data-test="tabs-mask-left" />
          <div
            v-if="showRightMask"
            class="pointer-events-none absolute inset-y-0 right-0 z-10 w-4 bg-gradient-to-l from-white to-transparent dark:from-[#181820]"
            data-test="tabs-mask-right" />
        </div>
      </div>

      <!-- Panel area: scrolls on BOTH axes, so a panel that does not fit the
           current width/height scrolls instead of being squeezed or clipped.
           The panel is lazily imported and mounted while its tab is active
           (unmounting tears its streams down); an empty hint shows otherwise. -->
      <div
        data-panel-body
        class="flex-1 min-h-0 overflow-auto">
        <!-- No KeepAlive on purpose: unmounting the panel closes its live
             streams, and re-adding a tab starts them again. -->
        <component
          :is="activePanel"
          v-if="activePanel"
          :key="store.activeTabId ?? 'none'"
          class="h-full"
          :payload="activeTabPayload"
          :style="{ minWidth: `${PANEL_MIN_WIDTH}px`, minHeight: `${PANEL_MIN_HEIGHT}px` }"
          @saved="emit('saved')" />
        <div
          v-if="!activePanel"
          class="h-full flex flex-col items-center justify-center gap-2 px-4 text-center text-xs text-gray-500 dark:text-gray-400">
          <i class="pi pi-window-maximize text-lg"></i>
          <span>{{ t('rightSidebar.empty') }}</span>
        </div>
      </div>
    </div>
  </aside>
</template>

<script setup lang="ts">
import WorkbenchIcon from '~/components/WorkbenchIcon.vue';
import { loadPanel } from '~/common/panel-loader';
import { computed, nextTick, onBeforeUnmount, onMounted, ref, useTemplateRef, watch } from 'vue';
import type { Component } from 'vue';
import { useI18n } from 'vue-i18n';
import {
  PANEL_GROUPS,
  groupOfKind,
  RIGHT_SIDEBAR_PANEL_MIN_HEIGHT,
  RIGHT_SIDEBAR_PANEL_MIN_WIDTH,
  type PanelGroup,
  type RightSidebarPanelKind,
  type RightSidebarScope,
  type RightSidebarTab
} from '~/stores/right-sidebar';
import { useSidebarWidthStore } from '~/stores/sidebar-width';
import { useUiStore } from '~/stores/ui';
import type { FileMentionPayload } from '~/composables/use-file-mention';
import { middleMinWidth } from '@/common/layout';
import { TITLEBAR_HEIGHT } from '@/common/titlebar';
import { isTauriRuntime } from '~/utils/project-directory';
import RecentClosedTabsMenu from './RecentClosedTabsMenu.vue';
import ToolbarPopover from './ToolbarPopover.vue';

/** The session the main area shows (the recent-tabs menu filters by it). */
const props = withDefaults(defineProps<{ sessionId?: string; extraWidth?: number }>(), { extraWidth: 0 });

const { t } = useI18n({ useScope: 'local' });

/**
 * Height of the custom title bar the maximized overlay must start below. The
 * overlay is fixed and full-window; leaving the bar uncovered keeps its window
 * controls reachable. The Web build has no custom bar (0).
 */
const titlebarInset = isTauriRuntime() ? TITLEBAR_HEIGHT : 0;

const store = useRightSidebarStore();
/**
 * What the DOM renders: the stored width plus the share the shell hands over
 * while the conversation column is floated. Presentation-only — the store is
 * never written — so docking the chat restores this column exactly.
 */
const displayWidth = computed(() => store.width + Math.max(0, props.extraWidth));
/**
 * Pixels the left column plus the conversation's floor need. The drag ceiling
 * subtracts them so the stored width is always one the flex row can actually
 * render — without it a wide drag stored 65% while the DOM stopped sooner.
 */
const leftSidebar = useSidebarWidthStore();
const ui = useUiStore();
const reservedWidth = () => (ui.sidebarCollapsed ? 0 : leftSidebar.width) + middleMinWidth(window.innerWidth);

/**
 * A tab's strip label: its kind's name, plus `` N`` when several tabs of that
 * kind are open (the toolbox opens a browser / terminal per click, and two tabs
 * both reading Browser would be indistinguishable).
 * @param tab
 * @param tab.id
 * @param tab.kind
 */
const tabLabel = (tab: RightSidebarTab): string => {
  // Count only the SAME visible group: twins in another session must not shift
  // this session's numbering.
  const sameKind = store.tabsInScope(tab.scope).filter(candidate => candidate.kind === tab.kind);
  const base = t(`rightSidebar.${tab.kind}`);
  if (sameKind.length <= 1) return base;
  return `${base} ${sameKind.findIndex(candidate => candidate.id === tab.id) + 1}`;
};

/** The group tabs, in display order (session first, then the global tools). */
const SCOPES: ReadonlyArray<RightSidebarScope> = ['session', 'global'];

/** Functional-group definitions for the group pill row (S6). */
const GROUP_ENTRIES = Object.entries(PANEL_GROUPS) as Array<
  [PanelGroup, { labelKey: string; icon: string; kinds: RightSidebarPanelKind[] }]
>;

/**
 * Tabs the strip renders (S6): the active functional group's tabs when the store
 * exposes the grouping API, otherwise the legacy scope list. The fallback keeps
 * older store doubles (unit tests mounting this component with a fake store)
 * working unchanged — the group feature is additive.
 */
const stripTabs = computed<RightSidebarTab[]>(() => store.groupTabs ?? store.tabsInScope(store.activeScope));

/**
 * All open tabs for the arrange popover, including ones hidden by the active
 * functional group. Move buttons are enabled only inside the tab's own group.
 */
const arrangeEntries = computed(() => {
  const all = store.tabs ?? [];
  return all.map(tab => {
    const group = groupOfKind(tab.kind);
    const groupIds = all.filter(candidate => groupOfKind(candidate.kind) === group).map(candidate => candidate.id);
    const position = groupIds.indexOf(tab.id);
    return {
      tab,
      group,
      canMoveLeft: position > 0,
      canMoveRight: position >= 0 && position < groupIds.length - 1
    };
  });
});

/**
 * Switch the visible functional group (no-op against doubles without the API).
 * @param group
 */
function setGroup(group: PanelGroup): void {
  // The real store also reselects a tab that is visible in the new group AND
  // the current session/global scope; older doubles just expose activeGroup.
  if (store.setActiveGroup) store.setActiveGroup(group);
  else if (store.activeGroup !== undefined) store.activeGroup = group;
}

/** A search hit: the panel kind, its localized label, and its functional group. */
interface PanelSearchResult {
  kind: RightSidebarPanelKind;
  label: string;
  group: PanelGroup;
}
/** Current search box text. */
const searchQuery = ref('');
/** The merged group/search popover and its input (focused on open). */
const panelPickerRef = ref<InstanceType<typeof ToolbarPopover> | null>(null);
const pickerSearchRef = ref<HTMLInputElement | null>(null);
watch(
  () => Boolean(panelPickerRef.value?.open),
  isOpen => {
    if (isOpen) void nextTick(() => pickerSearchRef.value?.focus());
  }
);
/** Cross-group matches for the current query; empty while the box is blank. */
const searchResults = computed<PanelSearchResult[]>(() => {
  if (!searchQuery.value.trim()) return [];
  return store.searchPanels?.(searchQuery.value, key => t(key)) ?? [];
});
/**
 * Open a searched panel (openTab reveals its group) and clear the box.
 * @param kind
 */
function selectPanel(kind: RightSidebarPanelKind): void {
  store.openTab(kind);
  searchQuery.value = '';
}

/**
 * Fade the title's last few pixels instead of truncating it with an ellipsis.
 *
 * The span is the tab's flexible item (`min-w-0 flex-1`), so 100% is the
 * visible width already excluding the close button — no per-state offset is
 * needed (an offset would only slide the fade on hover, which reads as the
 * title shifting).
 */
const TAB_TITLE_MASK: Record<string, string> = {
  maskImage: 'linear-gradient(to right, black calc(100% - 0.5rem), transparent)',
  WebkitMaskImage: 'linear-gradient(to right, black calc(100% - 0.5rem), transparent)'
};

/** The tab row's scroller (overflow amount + fade sides). */
const tabsViewport = useTemplateRef<HTMLElement>('tabsViewport');
/** Tabs currently on screen: the active group's list. */
const visibleTabCount = computed(() => stripTabs.value.length);
const { isOverflowing, showLeftMask, showRightMask } = useTabsOverflow(tabsViewport, visibleTabCount);

/** Lazy panel components: the chunk loads when a tab of that kind first mounts. */
const loaders = {
  fileViewer: () => import('./FileViewerPanel.vue'),
  logs: () => import('./LogsPanel.vue'),
  stats: () => import('./StatsPanel.vue'),
  knowledgeGraph: () => import('./KnowledgeGraphPanel.vue'),
  skills: () => import('./SkillsPanel.vue'),
  systemConfig: () => import('./ConfigPanel.vue'),
  persona: () => import('./PersonaPanel.vue'),
  memory: () => import('./MemoryPanel.vue'),
  heartbeat: () => import('./HeartbeatPanel.vue'),
  cron: () => import('./CronPanel.vue'),
  extend: () => import('./ExtendPanel.vue'),
  webSearch: () => import('./WebSearchPanel.vue'),
  account: () => import('./AccountSettingsPanel.vue'),
  notification: () => import('./NotificationPanel.vue'),
  sessionPreset: () => import('./SessionPresetPanel.vue'),
  gitDiff: () => import('./GitDiffPanel.vue'),
  contextViewer: () => import('./ContextViewerPanel.vue'),
  trajectory: () => import('./TrajectoryPanel.vue'),
  subagentActivity: () => import('./SubagentActivityPanel.vue'),
  taskFlowBoard: () => import('./TaskFlowBoardPanel.vue'),
  sessionActivity: () => import('./SessionActivityPanel.vue'),
  tokenBudget: () => import('./TokenBudgetPanel.vue'),
  browser: () => import('./BrowserPanel.vue'),
  terminal: () => import('./TerminalPanel.vue'),
  whiteboard: () => import('./WhiteboardPanel.vue'),
  sideChat: () => import('./SideChatPanel.vue'),
  expertEdit: () => import('./ExpertEditPanel.vue'),
  teamEdit: () => import('./TeamEditPanel.vue'),
  expertSession: () => import('./ExpertSessionPanel.vue'),
  highRiskGuard: () => import('./HighRiskGuardPanel.vue')
};

/**
 * Panels that save session-scoped content (system config, persona, memory,
 * heartbeat) report it so the shell can re-read the session's character
 * snapshot — the shell used to listen on the dialogs directly.
 */
const emit = defineEmits<{ saved: []; 'close-tab': [tab: RightSidebarTab] }>();

/** Laying-out floor of a mounted panel (the body scrolls below it). */
const PANEL_MIN_WIDTH = RIGHT_SIDEBAR_PANEL_MIN_WIDTH;
const PANEL_MIN_HEIGHT = RIGHT_SIDEBAR_PANEL_MIN_HEIGHT;

/** The active tab, or null (no tabs / stale id / a tab of another session). */
const activeTab = computed(() => {
  const tab = store.tabs.find(candidate => candidate.id === store.activeTabId) ?? null;
  if (!tab) return null;
  if (tab.scope === 'session' && tab.sessionId !== undefined && tab.sessionId !== store.activeSessionId) {
    return null;
  }
  // Never render a body from a tab the strip is currently hiding: the group
  // pills and the scope pills are independent filters.
  if (!stripTabs.value.some(candidate => candidate.id === tab.id)) return null;
  return tab;
});

/**
 * The active tab's kind, or null. Null also when the active tab belongs to the
 * OTHER group than the one being browsed: a group switch shows that group's tabs
 * (its empty state when it has none), never the other group's panel.
 */
const activeKind = computed<RightSidebarPanelKind | null>(() =>
  activeTab.value && activeTab.value.scope === store.activeScope ? activeTab.value.kind : null
);

/** The panel component to render (null → the empty state). */
// Cache component definitions only. A closed tab still releases its instance and subscriptions.
const panelTypes = new Map<RightSidebarPanelKind, Component>();
const attempt = ref(0);
const activePanel = computed<Component | null>(() => {
  const kind = activeKind.value;
  if (!kind) return null;
  const generation = attempt.value;
  const ready = panelTypes.get(kind);
  if (ready) return ready;
  const panel = loadPanel(loaders[kind], () => {
    panelTypes.delete(kind);
    attempt.value = generation + 1;
  });
  panelTypes.set(kind, panel);
  return panel;
});
const wide = computed(
  () =>
    props.extraWidth <= 0 &&
    ['systemConfig', 'persona', 'sessionPreset', 'expertEdit', 'teamEdit', 'knowledgeGraph'].includes(
      activeKind.value ?? ''
    )
);
const panelElement = useTemplateRef<HTMLElement>('panelElement');
function escapePanel(event: KeyboardEvent) {
  if (event.defaultPrevented || event.isComposing || panelPickerRef.value?.open) return;
  if ((event.target as HTMLElement).closest('input,textarea,[contenteditable=true],[role=combobox],.p-dialog')) return;
  if (wide.value || store.maximized || window.innerWidth <= 1120) backToChat();
}
function backToChat() {
  if (store.maximized) store.toggleMaximized();
  else store.collapsed = true;
}
/** The active tab's own data (the file viewer's path, a toolbox panel's
 *  instance key…); undefined for the kinds that carry none. */
const activeTabPayload = computed<
  | {
      path?: string;
      hash?: string;
      instance?: string;
      url?: string;
      sessionId?: string;
      boardId?: string;
      parentSessionId?: string;
      inherited?: boolean;
      quote?: string;
      source?: string;
      prefillQuote?: boolean;
      runId?: string;
      expertName?: string | null;
      teamName?: string | null;
    }
  | undefined
>(() => activeTab.value?.payload);

/**
 * Whether a tab can be dragged into the composer as a file mention. Only the
 * file viewer carries a workspace path; the settings editors have nothing to
 * reference.
 * @param tab
 */
const isDraggableTab = (tab: RightSidebarTab): boolean => tab.kind === 'fileViewer' && !!tab.payload?.path;

/**
 * Start a drag carrying the tab's file as a mention (the composer's drop
 * handler reads the custom MIME and appends a chip).
 * @param event
 * @param tab
 */
const onTabDragStart = (event: DragEvent, tab: RightSidebarTab): void => {
  const path = tab.payload?.path;
  if (!path || !event.dataTransfer) return;
  const payload: FileMentionPayload = {
    type: 'file',
    path,
    name: path.split('/').pop() ?? path
  };
  event.dataTransfer.setData(FILE_MENTION_MIME, JSON.stringify(payload));
  event.dataTransfer.setData('text/plain', buildMentionText(payload));
  event.dataTransfer.effectAllowed = 'copy';
};

/** Keep the store usable from the template without unwrapping refs manually. */
const collapsed = computed(() => store.collapsed);

/**
 * Whether the body is in the DOM. It stays mounted for the length of the
 * collapse animation (the slide-out needs something to slide) and is removed
 * once the shell has reached `w-0`, which is what tears the panel's streams
 * down. Expanding re-mounts it immediately so the panel slides back in.
 */
const contentMounted = ref(!collapsed.value);
/** Matches the shell's `duration-300`, plus a frame so the slide is not cut short. */
const COLLAPSE_ANIMATION_MS = 320;
let unmountTimer: ReturnType<typeof setTimeout> | undefined;

watch([wide, collapsed], async ([isWide, closed]) => {
  if (closed || (!isWide && window.innerWidth > 1120)) return;
  await nextTick();
  panelElement.value?.querySelector<HTMLElement>('[data-test=panel-back]')?.focus({ preventScroll: true });
});
watch(collapsed, isCollapsed => {
  if (unmountTimer) clearTimeout(unmountTimer);
  if (!isCollapsed) {
    contentMounted.value = true;
    return;
  }
  unmountTimer = setTimeout(() => {
    contentMounted.value = false;
  }, COLLAPSE_ANIMATION_MS);
});

/** Width drag: pointer position at pointerdown + the width it started from. */
const dragging = ref(false);
let dragStartX = 0;
let dragStartWidth = 0;

/**
 * Follow the pointer: the panel is right-anchored, so moving LEFT (dx < 0)
 * widens it. `setWidth` clamps each step into the allowed band, so the drag
 * can never exceed the maximum or collapse the panel below its minimum.
 * @param event Pointer move event.
 */
const onDragMove = (event: PointerEvent) => {
  if (!dragging.value) return;
  store.setWidth(dragStartWidth - (event.clientX - dragStartX), window.innerWidth, reservedWidth());
};

/** End the drag and detach the window listeners. */
const stopDrag = () => {
  if (!dragging.value) return;
  dragging.value = false;
  window.removeEventListener('pointermove', onDragMove);
  window.removeEventListener('pointerup', stopDrag);
  window.removeEventListener('pointercancel', stopDrag);
};

/**
 * Start a width drag from the left-edge handle.
 * @param event Pointer down event on the handle.
 */
const startDrag = (event: PointerEvent) => {
  dragging.value = true;
  dragStartX = event.clientX;
  dragStartWidth = store.width;
  window.addEventListener('pointermove', onDragMove);
  window.addEventListener('pointerup', stopDrag);
  window.addEventListener('pointercancel', stopDrag);
  event.preventDefault();
};

/**
 * Keep the panel inside its band when the window is resized: a width saved on a
 * wide window would otherwise overflow a narrower one.
 */
const fitToViewport = () => store.fitToViewport(window.innerWidth, reservedWidth());

onMounted(() => {
  fitToViewport();
  window.addEventListener('resize', fitToViewport);
});

onBeforeUnmount(() => {
  stopDrag();
  window.removeEventListener('resize', fitToViewport);
  if (unmountTimer) clearTimeout(unmountTimer);
});
</script>

<i18n lang="json">
{
  "zh": {
    "rightSidebar": {
      "fileViewer": "项目文件",
      "account": "账户",
      "logs": "日志查看",
      "skills": "技能",
      "systemConfig": "系统配置",
      "persona": "预设角色",
      "notification": "通知",
      "maximize": "放大到整个视口",
      "restore": "还原面板宽度",
      "memory": "记忆",
      "heartbeat": "心跳",
      "cron": "定时任务",
      "extend": "扩展",
      "webSearch": "模型联网",
      "knowledgeGraph": "知识图谱",
      "resize": "拖动调整宽度",
      "stats": "统计",
      "closeTab": "关闭标签页",
      "empty": "暂无标签页，从菜单或工具栏添加",
      "sessionActivity": "活动总览",
      "taskFlowBoard": "任务看板",
      "subagentActivity": "智能体实况",
      "sessionPreset": "预设角色",
      "gitDiff": "提交差异",
      "contextViewer": "Agent 上下文",
      "trajectory": "轨迹",
      "browser": "浏览器",
      "terminal": "终端",
      "whiteboard": "白板",
      "sideChat": "侧聊",
      "tokenBudget": "Token 预算",
      "expertEdit": "专家编辑",
      "highRiskGuard": "高危防护",
      "group": {
        "session": "会话",
        "tools": "工具",
        "config": "配置"
      },
      "searchPanel": "搜索面板...",
      "panelPicker": "面板",
      "arrangeTabs": "排列标签页",
      "arrangeTabsHint": "列出全部已打开的标签页；箭头在同一功能组内左移或右移。",
      "moveTabLeft": "左移标签页",
      "moveTabRight": "右移标签页",
      "scopes": {
        "session": "当前会话",
        "global": "全局"
      },
      "scopeEmpty": "该分组暂无标签页"
    }
  },
  "en": {
    "rightSidebar": {
      "fileViewer": "Project files",
      "account": "Account",
      "logs": "Logs",
      "skills": "Skills",
      "systemConfig": "System Config",
      "persona": "Presets & Role",
      "notification": "Notifications",
      "maximize": "Expand to the full viewport",
      "restore": "Restore the panel width",
      "memory": "Memory",
      "heartbeat": "Heartbeat",
      "cron": "Scheduled Tasks",
      "extend": "Extend",
      "webSearch": "Web Search",
      "knowledgeGraph": "Knowledge Graph",
      "resize": "Drag to resize",
      "stats": "Statistics",
      "closeTab": "Close tab",
      "empty": "No tabs yet — add one from the menu or toolbar",
      "sessionActivity": "Session Activity",
      "taskFlowBoard": "Task Board",
      "subagentActivity": "Agent Activity",
      "sessionPreset": "Presets & Role",
      "gitDiff": "Commit diff",
      "contextViewer": "Agent context",
      "trajectory": "Trajectory",
      "browser": "Browser",
      "terminal": "Terminal",
      "whiteboard": "Whiteboard",
      "sideChat": "Side chat",
      "tokenBudget": "Token budget",
      "expertEdit": "Expert editor",
      "highRiskGuard": "High-risk guard",
      "group": {
        "session": "Session",
        "tools": "Tools",
        "config": "Config"
      },
      "searchPanel": "Search panels...",
      "panelPicker": "Panels",
      "arrangeTabs": "Arrange tabs",
      "arrangeTabsHint": "Lists every open tab; arrows move it left/right within its own functional group.",
      "moveTabLeft": "Move tab left",
      "moveTabRight": "Move tab right",
      "scopes": {
        "session": "This session",
        "global": "Global"
      },
      "scopeEmpty": "No tabs in this group"
    }
  },
  "ja": {
    "rightSidebar": {
      "fileViewer": "プロジェクトファイル",
      "account": "アカウント",
      "logs": "ログ表示",
      "skills": "スキル",
      "systemConfig": "システム設定",
      "persona": "プリセットと役割",
      "notification": "通知",
      "maximize": "ビューポート全体に拡大",
      "restore": "パネル幅に戻す",
      "memory": "メモリ",
      "heartbeat": "ハートビート",
      "cron": "定期タスク",
      "extend": "拡張",
      "webSearch": "モデル検索",
      "knowledgeGraph": "ナレッジグラフ",
      "resize": "ドラッグで幅を変更",
      "stats": "統計",
      "closeTab": "タブを閉じる",
      "empty": "タブがありません。メニューまたはツールバーから追加",
      "sessionActivity": "セッション実況",
      "taskFlowBoard": "タスクボード",
      "subagentActivity": "エージェント実況",
      "sessionPreset": "プリセットと役割",
      "gitDiff": "コミット差分",
      "contextViewer": "エージェント コンテキスト",
      "trajectory": "軌跡",
      "browser": "ブラウザ",
      "terminal": "ターミナル",
      "whiteboard": "ホワイトボード",
      "sideChat": "サイドチャット",
      "tokenBudget": "Token 予算",
      "expertEdit": "エキスパート編集",
      "highRiskGuard": "高リスク保護",
      "group": {
        "session": "セッション",
        "tools": "ツール",
        "config": "設定"
      },
      "searchPanel": "パネルを検索...",
      "panelPicker": "パネル",
      "arrangeTabs": "タブを並べ替え",
      "arrangeTabsHint": "開いているすべてのタブを表示します。矢印で同じ機能グループ内を左右に移動できます。",
      "moveTabLeft": "タブを左へ移動",
      "moveTabRight": "タブを右へ移動",
      "scopes": {
        "session": "現在のセッション",
        "global": "グローバル"
      },
      "scopeEmpty": "このグループにタブはありません"
    }
  },
  "ko": {
    "rightSidebar": {
      "fileViewer": "프로젝트 파일",
      "account": "계정",
      "logs": "로그 보기",
      "skills": "스킬",
      "systemConfig": "시스템 설정",
      "persona": "프리셋과 역할",
      "notification": "알림",
      "maximize": "뷰포트 전체로 확대",
      "restore": "패널 너비로 복원",
      "memory": "메모리",
      "heartbeat": "하트비트",
      "cron": "예약 작업",
      "extend": "확장",
      "webSearch": "모델 검색",
      "knowledgeGraph": "지식 그래프",
      "resize": "드래그하여 너비 조절",
      "stats": "통계",
      "closeTab": "탭 닫기",
      "empty": "탭이 없습니다. 메뉴 또는 툴바에서 추가",
      "sessionActivity": "세션 활동",
      "taskFlowBoard": "작업 보드",
      "subagentActivity": "에이전트 활동",
      "sessionPreset": "프리셋과 역할",
      "gitDiff": "커밋 diff",
      "contextViewer": "에이전트 컨텍스트",
      "trajectory": "궤적",
      "browser": "브라우저",
      "terminal": "터미널",
      "whiteboard": "화이트보드",
      "sideChat": "사이드 채팅",
      "tokenBudget": "Token 예산",
      "expertEdit": "전문가 편집",
      "highRiskGuard": "고위험 보호",
      "group": {
        "session": "세션",
        "tools": "도구",
        "config": "설정"
      },
      "searchPanel": "패널 검색...",
      "panelPicker": "패널",
      "arrangeTabs": "탭 정렬",
      "arrangeTabsHint": "열려 있는 모든 탭을 표시합니다. 화살표로 같은 기능 그룹 안에서 좌우로 이동할 수 있습니다.",
      "moveTabLeft": "탭 왼쪽으로 이동",
      "moveTabRight": "탭 오른쪽으로 이동",
      "scopes": {
        "session": "현재 세션",
        "global": "전역"
      },
      "scopeEmpty": "이 그룹에 탭이 없습니다"
    }
  }
}
</i18n>

<style scoped>
/* The tab strip scrolls horizontally when the panel is narrow; keep a thin,
   unobtrusive scrollbar so the off-screen tabs stay reachable. */
[data-test='tabs-viewport'] {
  scrollbar-width: thin;
  scrollbar-color: rgba(156, 163, 175, 0.4) transparent;
}
[data-test='tabs-viewport']::-webkit-scrollbar {
  height: 4px;
}
[data-test='tabs-viewport']::-webkit-scrollbar-thumb {
  background-color: rgba(156, 163, 175, 0.4);
  border-radius: 2px;
}
[data-test='tabs-viewport']::-webkit-scrollbar-track {
  background: transparent;
}
</style>
