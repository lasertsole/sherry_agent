<template>
  <div
    class="flex min-h-0 flex-1 flex-col"
    data-test="session-list-panel">
    <!-- New chat -->
    <Button
      icon="pi pi-comment"
      :label="t('toolbar.newChat')"
      class="mb-3"
      @click="handleCreateSession"
      size="small" />
    <!-- View mode + sort: workspace keeps the project grouping, timeline is a
         flat list; sort picks the timestamp both modes order by. The two
         group-wide buttons only exist in workspace (timeline has no headers). -->
    <div class="mb-2 flex flex-wrap items-center gap-1">
      <SelectButton
        v-model="viewMode"
        :options="viewModeOptions"
        option-label="label"
        option-value="value"
        :allow-empty="false"
        size="small"
        data-test="session-view-mode" />
      <Button
        v-if="viewMode === 'workspace'"
        icon="pi pi-angle-double-down"
        :title="t('history.expandAll')"
        :aria-label="t('history.expandAll')"
        size="small"
        text
        severity="secondary"
        data-test="session-expand-all"
        @click="expandAllGroups" />
      <Button
        v-if="viewMode === 'workspace'"
        icon="pi pi-angle-double-up"
        :title="t('history.collapseAll')"
        :aria-label="t('history.collapseAll')"
        size="small"
        text
        severity="secondary"
        data-test="session-collapse-all"
        @click="collapseAllGroups" />
      <!-- Sort is a compact glyph (ZCode parity): the two timestamp modes live
           in a dropdown instead of a two-segment SelectButton, so the header
           row stays narrow. The active mode carries the check icon. -->
      <Button
        icon="pi pi-sort-alt"
        :title="t('history.sort')"
        :aria-label="`${t('history.sort')}：${currentSortLabel}`"
        size="small"
        text
        severity="secondary"
        class="ml-auto"
        data-test="session-sort-by"
        @click="toggleSortMenu" />
      <Menu
        ref="sortMenu"
        :model="sortMenuItems"
        popup>
        <template #start>
          <div class="px-3 pt-1 pb-2 text-xs font-medium text-gray-500 dark:text-gray-400 select-none">
            {{ t('history.sort') }}
          </div>
        </template>
      </Menu>
    </div>
    <!-- Filter toggle -->
    <div
      class="flex items-center mb-2 cursor-pointer select-none text-xs text-[#868686]"
      role="button"
      tabindex="0"
      :aria-expanded="showSessionFilters"
      @click="showSessionFilters = !showSessionFilters"
      @keydown.enter.prevent="showSessionFilters = !showSessionFilters"
      @keydown.space.prevent="showSessionFilters = !showSessionFilters">
      <span>{{ t('history.filterToggle') }}</span>
      <i
        :class="[
          'pi pi-chevron-down text-xs ml-auto transition-transform duration-200',
          { 'rotate-180': showSessionFilters }
        ]" />
    </div>
    <!-- Keyword-only filter: the date-range control was removed with the
         grouped single-line layout (ZCode parity). -->
    <div
      v-if="showSessionFilters"
      class="flex flex-col gap-2 mb-3">
      <InputText
        v-model="searchKeyword"
        class="w-full"
        :placeholder="t('history.searchPlaceholder')"
        data-test="session-search" />
      <Button
        v-if="hasActiveFilters"
        icon="pi pi-filter-slash"
        :label="t('history.clearFilter')"
        size="small"
        text
        severity="secondary"
        @click="clearFilters" />
    </div>
    <!-- Windowed, grouped session list: project headers and one-line rows share
         the virtualizer so a collapsed group costs exactly one row. -->
    <div
      ref="sessionsScrollRef"
      class="overflow-auto flex-1">
      <div
        v-if="filteredHistoryList.length === 0"
        class="flex items-center justify-center h-full w-full text-[#868686]">
        {{ hasActiveFilters ? t('history.noSearchResults') : t('history.noSessions') }}
      </div>
      <div
        v-else
        class="relative w-full shrink-0"
        :style="{ height: `${sessionTotalSize}px` }">
        <div
          v-for="entry in sessionVisibleRows"
          :key="String(entry.v.key)"
          :ref="el => sessionVirtualizer.measureElement(el as HTMLElement)"
          :data-index="entry.v.index"
          class="absolute left-0 top-0 w-full"
          :style="{ transform: `translateY(${entry.v.start}px)` }">
          <!-- Project / pinned header (collapsible) -->
          <div
            v-if="entry.row.kind === 'header'"
            class="flex h-7 cursor-pointer select-none items-center gap-1 px-2 text-xs text-gray-500 dark:text-gray-400"
            :data-test="`session-group-${entry.row.name}`"
            role="button"
            tabindex="0"
            :aria-expanded="!entry.row.collapsed"
            @click="toggleGroup(entry.row.groupKey)"
            @keydown.enter.prevent="toggleGroup(entry.row.groupKey)"
            @keydown.space.prevent="toggleGroup(entry.row.groupKey)">
            <i
              :class="entry.row.collapsed ? 'pi pi-chevron-right' : 'pi pi-chevron-down'"
              class="text-[10px]" />
            <span class="min-w-0 flex-1 truncate">{{ entry.row.name }}</span>
            <span class="shrink-0 text-gray-400 dark:text-gray-500">{{ entry.row.count }}</span>
          </div>
          <!-- Single-line session row -->
          <div
            v-else
            class="flex items-center gap-1"
            :class="batchMode ? 'h-8' : ''">
            <Checkbox
              v-if="batchMode"
              class="wb-session-check"
              :model-value="selectedSessionIds.includes(entry.row.item.id)"
              binary
              :aria-label="entry.row.item.title"
              @update:model-value="checked => toggleSessionSelection(sessionIdOf(entry.row), checked === true)" />
            <HistoryItem
              class="min-w-0 flex-1"
              :history-record="entry.row.item"
              :is-active="currentSessionId === entry.row.item.id"
              :pinned="pinnedSessions.has(entry.row.item.id)"
              @choose-session="handleToggleSession"
              @context-menu="openSessionMenu" />
          </div>
        </div>
      </div>
    </div>
    <div
      v-if="!batchMode"
      class="h-17 flex items-center justify-end gap-2">
      <Button
        icon="pi pi-check-square"
        :label="t('history.batchMode')"
        size="small"
        text
        severity="secondary"
        data-test="batch-mode-toggle"
        @click="batchMode = true" />
    </div>
    <div
      v-else
      class="wb-batch-bar">
      <label class="wb-batch-action">
        <Checkbox
          class="wb-session-check"
          :model-value="isCheckAllSession"
          :indeterminate="isIndeterminate"
          binary
          @update:model-value="handleToggleSelectAll" />
        <span class="truncate whitespace-nowrap">{{ t('history.selectAll') }}</span>
      </label>
      <Button
        icon="pi pi-trash"
        :label="t('history.batchDelete')"
        class="wb-batch-action wb-batch-delete"
        size="small"
        severity="danger"
        text
        :disabled="selectedSessionIds.length === 0 || batchDeleting"
        :loading="batchDeleting"
        v-debounce:click.500="handleBatchDelete" />
      <button
        type="button"
        :aria-label="t('common.cancel')"
        :title="t('common.cancel')"
        class="wb-batch-exit"
        data-test="batch-mode-exit"
        @click="exitBatchMode">
        <i
          class="pi pi-arrow-left"
          aria-hidden="true"></i>
      </button>
    </div>
    <!-- One menu for the whole list: rows emit their right-click upward. -->
    <ContextMenu
      ref="sessionMenuRef"
      :model="sessionMenuItems"
      data-test="session-context-menu" />
    <AddToExpertDialog
      v-model:visible="addToExpertVisible"
      :session-id="addToExpertSessionId"
      :session-title="addToExpertTitle"
      @created="onAddedToExpert" />
    <!-- Rename moved out of the row: a single-line row has no room for an input. -->
    <Dialog
      v-model:visible="renameDialogVisible"
      modal
      :header="t('history.editTitle')"
      :style="{ width: '26rem' }"
      data-test="session-rename-dialog">
      <InputText
        ref="renameInputRef"
        v-model="renameDraft"
        class="w-full"
        :maxlength="SESSION_TITLE_MAX_LENGTH"
        :placeholder="t('history.titlePlaceholder')"
        :aria-label="t('history.editTitle')"
        data-test="session-rename-input"
        @keydown.enter.stop.prevent="commitRename" />
      <div
        v-if="!isRenameDraftValid"
        class="mt-1 text-[10px] text-red-500">
        {{ t('history.titleInvalid') }}
      </div>
      <template #footer>
        <Button
          :label="t('common.cancel')"
          severity="secondary"
          text
          @click="renameDialogVisible = false" />
        <Button
          :label="t('common.save')"
          data-test="session-rename-save"
          @click="commitRename" />
      </template>
    </Dialog>
  </div>
</template>

<script setup lang="ts">
import HistoryItem from '../HistoryItem.vue';
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import type { SessionRecord } from '../../type.ts';
// eslint-disable-next-line @typescript-eslint/no-restricted-imports
import { listSideChatLinks, listSideChatChildren } from '~/composables/bridge/session';
import { isValidSessionTitle, SESSION_TITLE_MAX_LENGTH } from '@/common/utils';
import { useNewSessionStore } from '@/stores/new-session';
import { useRightSidebarStore } from '@/stores/right-sidebar';
import { usePinnedSessionsStore } from '@/stores/pinned-sessions';
import { useProjectDirectoryStore } from '@/stores/project-directory';
import ContextMenu from 'primevue/contextmenu';
// eslint-disable-next-line @typescript-eslint/no-restricted-imports
import { discardSideChatSession } from '~/composables/use-side-chat';
import { logUtil } from '~/utils/log';
// eslint-disable-next-line @typescript-eslint/no-restricted-imports
import { SESSION_ABORT_STREAM_EVENT } from '@/composables/messages';
// Values are Nuxt auto-imports from app/composables (components may not import
// that directory at runtime); only the types need an explicit import.
import type { SessionGroup } from '@/composables/sessionFilter';
import type { SessionListVirtualRow } from '@/composables/use-sidebar-virtual-rows';

import { ensureSessionCharacter } from '../session-character';
import AddToExpertDialog from '../asset-library/AddToExpertDialog.vue';
const { t } = useI18n();
/** Session id shown in the main column; synced with the shell/parent. */
const currentSessionId = defineModel<string | undefined>('currentSessionId');
/** Extra width added by the floated chat column (affects virtual row heights). */
const props = withDefaults(defineProps<{ extraWidth?: number }>(), { extraWidth: 0 });
const newSession = useNewSessionStore();
const router = useRouter();
const route = useRoute();
const localePath = useLocalePath();
const pinnedSessions = usePinnedSessionsStore();
const projectDirectoryStore = useProjectDirectoryStore();
const onSessionCreated = (meta: unknown) => {
  const row = meta as SessionRecord | null;
  if (!row?.id || historyList.value.some(item => item.id === row.id)) return;
  const parentTitle = row.parentSessionId
    ? historyList.value.find(item => item.id === row.parentSessionId)?.title
    : undefined;
  historyList.value = [{ ...row, parentTitle }, ...historyList.value];
};
on('session:created', onSessionCreated);
onBeforeUnmount(() => off('session:created', onSessionCreated));
const historyList = ref<SessionRecord[]>([]);
const sessionMenuRef = useTemplateRef<{ show: (event: Event) => void }>('sessionMenuRef');
const sessionMenuItems = ref<Array<{ label: string; icon: string; severity?: string; command: () => void }>>([]);
const addToExpertVisible = ref(false);
const addToExpertSessionId = ref('');
const addToExpertTitle = ref('');

function onAddedToExpert(): void {
  addToExpertVisible.value = false;
}

/** Pinned rows stay in their own section, never inside a project bucket. */
const PINNED_KEY = '__pinned__';

/** Collapsed group keys (the pinned section uses its reserved key). */
const COLLAPSED_KEY = 'sherry:session-groups:collapsed';
const VIEW_MODE_KEY = 'sherry:session-view-mode';
const SORT_BY_KEY = 'sherry:session-sort-by';
type SessionViewMode = 'workspace' | 'timeline';
type SessionSortBy = 'updated' | 'created';
const collapsedGroups = ref<Set<string>>(new Set());
try {
  const stored = JSON.parse(localStorage.getItem(COLLAPSED_KEY) || '[]');
  if (Array.isArray(stored)) collapsedGroups.value = new Set(stored.filter(v => typeof v === 'string'));
} catch {
  // A corrupt preference must never block the sidebar.
}

/** View mode: project grouping (workspace) or one flat list (timeline). */
const viewMode = ref<SessionViewMode>('workspace');
/** Timestamp both modes order by: last activity or creation. */
const sortBy = ref<SessionSortBy>('updated');
const viewModeOptions = computed(() => [
  { label: t('history.viewWorkspace'), value: 'workspace' },
  { label: t('history.viewTimeline'), value: 'timeline' }
]);
const sortOptions = computed<Array<{ label: string; value: SessionSortBy }>>(() => [
  { label: t('history.sortByUpdated'), value: 'updated' },
  { label: t('history.sortByCreated'), value: 'created' }
]);
/** Menu popup surface (`toggle(event)` is the only method this file uses). */
const sortMenu = ref<{ toggle: (event: Event) => void } | null>(null);
/** The label of the active sort mode, for the trigger's tooltip / a11y name. */
const currentSortLabel = computed(() => sortOptions.value.find(option => option.value === sortBy.value)?.label ?? '');
/** Dropdown entries: the active timestamp mode is check-marked. */
const sortMenuItems = computed(() =>
  sortOptions.value.map(option => ({
    label: option.label,
    icon: option.value === sortBy.value ? 'pi pi-check' : undefined,
    command: () => {
      sortBy.value = option.value;
    }
  }))
);

/**
 * Open the sort dropdown anchored on the trigger.
 * @param event Click event from the icon button.
 */
function toggleSortMenu(event: Event): void {
  sortMenu.value?.toggle(event);
}

/**
 * Read a persisted enum preference, ignoring missing/corrupt values.
 * @param key
 * @param allowed
 */
function readStoredPreference<T extends string>(key: string, allowed: readonly T[]): T | null {
  try {
    const stored = localStorage.getItem(key);
    return stored && (allowed as readonly string[]).includes(stored) ? (stored as T) : null;
  } catch {
    return null;
  }
}
/**
 * Persist an enum preference; private mode must not break the control.
 * @param key
 * @param value
 */
function writeStoredPreference(key: string, value: string): void {
  try {
    localStorage.setItem(key, value);
  } catch {
    // Private mode / disabled storage: the choice still applies in memory.
  }
}
watch(viewMode, value => writeStoredPreference(VIEW_MODE_KEY, value));
watch(sortBy, value => writeStoredPreference(SORT_BY_KEY, value));

function persistCollapsed(next: Set<string>): void {
  collapsedGroups.value = next;
  try {
    localStorage.setItem(COLLAPSED_KEY, JSON.stringify([...next]));
  } catch {
    // Private mode / disabled storage: the session still works in memory.
  }
}
function toggleGroup(key: string): void {
  const next = new Set(collapsedGroups.value);
  if (next.has(key)) next.delete(key);
  else next.add(key);
  persistCollapsed(next);
}
/**
 * The stable collapse key a group header uses (see buildGroupedSessionRows).
 * @param group
 */
function groupKeyOf(group: SessionGroup<SessionRecord>): string {
  return group.projectDir || `name:${group.name}`;
}
function collapseAllGroups(): void {
  const keys = sessionGroups.value.filter(group => group.projectDir !== PINNED_KEY && group.name).map(groupKeyOf);
  persistCollapsed(new Set(keys));
}
function expandAllGroups(): void {
  persistCollapsed(new Set());
}

function openSessionMenu(event: MouseEvent, id: string): void {
  sessionMenuItems.value = [
    {
      label: pinnedSessions.has(id) ? t('history.unpin') : t('history.pin'),
      icon: 'pi pi-thumbtack',
      command: () => pinnedSessions.toggle(id)
    },
    {
      label: t('history.editTitle'),
      icon: 'pi pi-pencil',
      command: () => startRename(id)
    },
    {
      label: t('assetLibrary.addSessionToExperts'),
      icon: 'pi pi-user-plus',
      command: () => {
        addToExpertSessionId.value = id;
        addToExpertTitle.value = historyList.value.find(item => item.id === id)?.title || '';
        addToExpertVisible.value = true;
      }
    },
    {
      label: t('common.delete'),
      icon: 'pi pi-trash',
      severity: 'danger',
      command: () => void handleDeleteSession(id)
    }
  ];
  sessionMenuRef.value?.show(event);
}

const showSessionFilters = ref(false);
const searchKeyword = ref('');

/**
 * The timestamp a row is ordered by under the current sort mode.
 * @param session
 */
function sortKeyOf(session: SessionRecord): number {
  const raw = sortBy.value === 'created' ? session.createTime : session.lastTime || session.createTime;
  return parseSessionCreateTime(raw)?.valueOf() ?? 0;
}

const filteredHistoryList = computed(() =>
  sortPinnedFirst(
    [...filterSessions(historyList.value, searchKeyword.value)].sort((a, b) => sortKeyOf(b) - sortKeyOf(a)),
    pinnedSessions.ids
  )
);

const sessionGroups = computed<Array<SessionGroup<SessionRecord>>>(() => {
  const pinned = filteredHistoryList.value.filter(s => pinnedSessions.has(s.id));
  const unpinned = filteredHistoryList.value.filter(s => !pinnedSessions.has(s.id));
  const pinnedGroup: Array<SessionGroup<SessionRecord>> = pinned.length
    ? [{ name: t('history.pinned'), projectDir: PINNED_KEY, sessions: pinned }]
    : [];
  if (viewMode.value === 'timeline') {
    // Flat list: the empty group name makes the row builder skip its header.
    return unpinned.length
      ? [...pinnedGroup, { name: '', projectDir: '__timeline__', sessions: unpinned }]
      : pinnedGroup;
  }
  return [...pinnedGroup, ...groupSessionsByProject(unpinned, t('history.ungrouped'), sortBy.value)];
});

const sessionsScrollRef = useTemplateRef<HTMLDivElement>('sessionsScrollRef');
const sessionRows = computed(() => buildGroupedSessionRows(sessionGroups.value, key => collapsedGroups.value.has(key)));
const {
  virtualizer: sessionVirtualizer,
  virtualRows: sessionVirtualRows,
  totalSize: sessionTotalSize,
  remeasure: remeasureSessions
} = useVirtualRows(
  sessionsScrollRef,
  () => sessionRows.value,
  index => (sessionRows.value[index]?.kind === 'header' ? SESSION_GROUP_HEADER_ESTIMATE_PX : SESSION_ROW_ESTIMATE_PX)
);
/** Pair each windowed item with its row model (the virtualizer exposes geometry only). */
const sessionVisibleRows = computed(() => sessionVirtualRows.value.map(v => ({ v, row: sessionRows.value[v.index]! })));

watch(
  () => props.extraWidth,
  () => remeasureSessions()
);
watch(searchKeyword, () => {
  const el = sessionsScrollRef.value;
  if (el) el.scrollTop = 0;
});
watch(
  () => sessionRows.value.length,
  () => remeasureSessions()
);

const hasActiveFilters = computed(() => searchKeyword.value.trim().length > 0);
const clearFilters = () => {
  searchKeyword.value = '';
};

/** Batch selection lives in the footer instead of a checkbox on every row. */
const batchMode = ref(false);
const selectedSessionIds = ref<string[]>([]);
function exitBatchMode(): void {
  batchMode.value = false;
  selectedSessionIds.value = [];
}
/**
 * Narrow a windowed row inside template callbacks (Vue loses v-if narrowing).
 * @param row The windowed row.
 * @returns The session id, or an empty string for a group header.
 */
function sessionIdOf(row: SessionListVirtualRow): string {
  return row.kind === 'session' ? row.item.id : '';
}
function toggleSessionSelection(id: string, checked: boolean): void {
  const next = new Set(selectedSessionIds.value);
  if (checked) next.add(id);
  else next.delete(id);
  selectedSessionIds.value = [...next];
}
const isCheckAllSession = computed(
  () =>
    filteredHistoryList.value.length > 0 &&
    filteredHistoryList.value.every(s => selectedSessionIds.value.includes(s.id))
);
const isIndeterminate = computed(() => {
  const visible = filteredHistoryList.value;
  const selectedVisible = visible.filter(s => selectedSessionIds.value.includes(s.id)).length;
  return selectedVisible > 0 && selectedVisible < visible.length;
});

const renameDialogVisible = ref(false);
const renameTargetId = ref('');
const renameDraft = ref('');
const renameInputRef = ref<{ $el: HTMLInputElement } | null>(null);
const isRenameDraftValid = computed(() => {
  const next = renameDraft.value.trim();
  return !next || isValidSessionTitle(next);
});
function startRename(id: string): void {
  renameTargetId.value = id;
  renameDraft.value = historyList.value.find(s => s.id === id)?.title || '';
  renameDialogVisible.value = true;
  void nextTick(() => {
    renameInputRef.value?.$el?.focus();
    renameInputRef.value?.$el?.select();
  });
}
function commitRename(): void {
  if (!renameDialogVisible.value) return;
  const title = renameDraft.value.trim();
  if (!title || !isValidSessionTitle(title)) {
    toastError(t('history.titleInvalid'));
    return;
  }
  renameDialogVisible.value = false;
  void handleRenameSession(renameTargetId.value, title);
}

const loadSessionList = async () => {
  try {
    const [sessions, branchLinks] = await Promise.all([
      getSessionList(),
      listSideChatLinks().catch(e => {
        logUtil.w('[loadSessionList] 分支关系查询失败：', e);
        return [];
      })
    ]);
    let localPlaceholders = historyList.value.filter(s => !sessions.some(row => row.id === s.id));
    const serverIds = new Set(sessions.map(row => row.id));
    const placeholders = await readCachedSessionMetaList();
    for (const p of placeholders) {
      if (serverIds.has(p.id)) clearCachedSessionMeta(p.id);
    }
    const localById = new Map<string, SessionRecord>();
    for (const p of placeholders) {
      // Empty sessions have no server row yet; their project binding is mirrored
      // in the Dexie placeholder (or the live store) so they group immediately.
      const projectDir = p.projectDir || projectDirectoryStore.stateFor(p.id).directory || '';
      localById.set(p.id, { id: p.id, title: p.title, createTime: p.createTime, projectDir });
    }
    for (const s of localPlaceholders) {
      const cached = localById.get(s.id);
      localById.set(s.id, {
        ...s,
        ...cached,
        projectDir: s.projectDir || cached?.projectDir || ''
      });
    }
    localPlaceholders = Array.from(localById.values());
    localPlaceholders.sort((a, b) => (b.createTime < a.createTime ? -1 : 1));
    const overrides = await readSessionTitleOverrides();
    historyList.value = [...localPlaceholders, ...sessions].map(item =>
      overrides.has(item.id) ? { ...item, title: overrides.get(item.id) ?? item.title, renamed: true } : item
    );
    if (branchLinks.length > 0) {
      const linkByChild = new Map(branchLinks.map(link => [link.childSessionId, link]));
      const titleById = new Map(historyList.value.map(row => [row.id, row.title]));
      historyList.value = historyList.value.map(row => {
        const link = linkByChild.get(row.id);
        if (!link) return row;
        return {
          ...row,
          parentSessionId: link.parentSessionId,
          forkTurnNum: link.forkTurnNum ?? undefined,
          parentTitle: titleById.get(link.parentSessionId)
        };
      });
    }
  } catch (error) {
    logUtil.w('[loadSessionList] 拉取会话列表失败：', error);
    try {
      const placeholders = await readCachedSessionMetaList();
      const localById = new Map<string, SessionRecord>();
      for (const p of placeholders) {
        localById.set(p.id, {
          id: p.id,
          title: p.title,
          createTime: p.createTime,
          projectDir: p.projectDir || projectDirectoryStore.stateFor(p.id).directory || ''
        });
      }
      for (const s of historyList.value) if (!localById.has(s.id)) localById.set(s.id, s);
      const overrides = await readSessionTitleOverrides();
      historyList.value = Array.from(localById.values()).map(item =>
        overrides.has(item.id) ? { ...item, title: overrides.get(item.id) ?? item.title, renamed: true } : item
      );
    } catch (cacheErr) {
      logUtil.w('[loadSessionList] 恢复本地占位会话失败：', cacheErr);
    }
  }
};

const handleCreateSession = () => newSession.openDialog();

const handleToggleSession = (id: string) => {
  const row = historyList.value.find(item => item.id === id);
  const metadata = (row as (SessionRecord & { metadata?: Record<string, unknown> }) | undefined)?.metadata;
  // Meeting sessions route to the meeting page (S5); team/chat stay in chat.
  if (row?.type === 'meeting' || metadata?.meeting_id) {
    const meetingId = row?.meetingId ?? (typeof metadata?.meeting_id === 'string' ? metadata.meeting_id : id);
    router.push(localePath(`/meeting/${meetingId}`));
    return;
  }
  if (currentSessionId.value === id) return;
  currentSessionId.value = id;
  ensureSessionCharacter(id);
  router.push(localePath(`/home/${id}`));
};

async function handleRenameSession(id: string, title: string) {
  if (!isValidSessionTitle(title)) return;
  const item = historyList.value.find(s => s.id === id);
  if (!item) return;
  item.title = title;
  item.renamed = true;
  await saveSessionTitleOverride(id, title);
}

const deletingSessionIds = ref<Set<string>>(new Set());
const batchDeleting = ref(false);

const handleDeleteSession = async (id: string) => {
  if (deletingSessionIds.value.has(id)) return;
  deletingSessionIds.value.add(id);
  try {
    const sideChatChildren = new Set<string>();
    try {
      for (const childSid of await listSideChatChildren(id)) sideChatChildren.add(childSid);
    } catch (error) {
      logUtil.w('[handleDeleteSession] side-chat child lookup failed:', error);
    }
    const rightSidebar = useRightSidebarStore();
    for (const tab of rightSidebar.tabs) {
      if (tab.kind !== 'sideChat' || tab.payload?.parentSessionId !== id) continue;
      if (tab.payload?.sessionId) sideChatChildren.add(tab.payload.sessionId);
    }
    const ok = await clearSession(id);
    if (!ok) {
      logUtil.e('[handleDeleteSession] Failed to delete session, keeping list item:', id);
      return;
    }
    for (const childSid of sideChatChildren) {
      try {
        await discardSideChatSession(childSid, id, { serverAlreadyPurged: true });
      } catch (error) {
        logUtil.w('[handleDeleteSession] side-chat cache cleanup failed:', error);
      }
      emit(SESSION_ABORT_STREAM_EVENT, childSid);
      rightSidebar.forgetSession(childSid);
      for (const tab of rightSidebar.tabs) {
        if (tab.kind === 'sideChat' && tab.payload?.sessionId === childSid) rightSidebar.closeTab(tab.id);
      }
    }
    rightSidebar.forgetSession(id);
    pinnedSessions.remove(id);
    for (const childSid of sideChatChildren) pinnedSessions.remove(childSid);
    historyList.value = historyList.value.filter(s => s.id !== id && !sideChatChildren.has(s.id));
    selectedSessionIds.value = selectedSessionIds.value.filter(sid => sid !== id && !sideChatChildren.has(sid));
    clearCachedCharacter(id);
    clearCachedSessionPreset(id);
    clearCachedSessionMeta(id);
    await clearSessionTitleOverride(id);
    emit(SESSION_ABORT_STREAM_EVENT, id);
    if (currentSessionId.value === id || (currentSessionId.value && sideChatChildren.has(currentSessionId.value))) {
      currentSessionId.value = undefined;
      router.push(localePath('/home'));
    }
  } catch (error) {
    logUtil.e('[handleDeleteSession] Exception deleting session, keeping list item:', id, error);
  } finally {
    deletingSessionIds.value.delete(id);
  }
};

const handleToggleSelectAll = (checked: boolean) => {
  const visibleIds = new Set(filteredHistoryList.value.map(s => s.id));
  if (checked) {
    selectedSessionIds.value = Array.from(new Set([...selectedSessionIds.value, ...visibleIds]));
  } else {
    selectedSessionIds.value = selectedSessionIds.value.filter(id => !visibleIds.has(id));
  }
};

const confirm = useConfirm();
const handleBatchDelete = () => {
  if (batchDeleting.value || selectedSessionIds.value.length === 0) return;
  confirm.require({
    header: t('common.confirmDelete'),
    message: t('history.batchDeleteConfirm'),
    acceptProps: { label: t('common.delete'), severity: 'danger', icon: 'pi pi-trash' },
    rejectProps: { label: t('common.cancel'), severity: 'secondary' },
    accept: () => void doBatchDeleteSessions()
  });
};
const doBatchDeleteSessions = async () => {
  batchDeleting.value = true;
  try {
    const ids = [...selectedSessionIds.value];
    const remain: string[] = [];
    let failed = false;
    for (const id of ids) {
      try {
        const ok = await clearSession(id);
        if (!ok) {
          failed = true;
          remain.push(id);
        }
      } catch (error) {
        failed = true;
        remain.push(id);
        logUtil.w('[handleBatchDelete] Exception deleting session:', id, error);
      }
    }
    const deleted = ids.filter(id => !remain.includes(id));
    if (deleted.length > 0) {
      const rightSidebar = useRightSidebarStore();
      for (const id of deleted) {
        rightSidebar.forgetSession(id);
        pinnedSessions.remove(id);
      }
      historyList.value = historyList.value.filter(s => !deleted.includes(s.id));
      for (const id of deleted) clearCachedCharacter(id);
      for (const id of deleted) clearCachedSessionPreset(id);
      for (const id of deleted) await clearSessionTitleOverride(id);
      for (const id of deleted) emit(SESSION_ABORT_STREAM_EVENT, id);
    }
    if (currentSessionId.value && deleted.includes(currentSessionId.value)) {
      currentSessionId.value = undefined;
      router.push(localePath('/home'));
    }
    selectedSessionIds.value = remain;
    if (failed && remain.length > 0) logUtil.w('[handleBatchDelete] Some sessions failed to delete, kept:', remain);
  } finally {
    batchDeleting.value = false;
  }
};

ensureSessionCharacter('default');
const refreshSessionListOnProjectDirChange = (meta: { sessionId: string }) => {
  const directory = projectDirectoryStore.stateFor(meta.sessionId).directory || '';
  // Move the row into its project bucket without waiting for the re-pull (an
  // empty session has no server row, so /sessions alone cannot regroup it).
  if (historyList.value.some(s => s.id === meta.sessionId)) {
    historyList.value = historyList.value.map(s => (s.id === meta.sessionId ? { ...s, projectDir: directory } : s));
  }
  void loadSessionList();
  // Mirror the binding into the Dexie placeholder so the group survives a
  // refresh before the session has its first server-side message.
  void db.sessions
    .get(meta.sessionId)
    .then(cached => (cached ? cacheSessionMeta({ ...cached, projectDir: directory }) : undefined))
    .catch(() => {});
};
on('session:project-dir-changed', refreshSessionListOnProjectDirChange);
onBeforeUnmount(() => off('session:project-dir-changed', refreshSessionListOnProjectDirChange));
onMounted(() => {
  const storedView = readStoredPreference(VIEW_MODE_KEY, ['workspace', 'timeline'] as const);
  if (storedView) viewMode.value = storedView;
  const storedSort = readStoredPreference(SORT_BY_KEY, ['updated', 'created'] as const);
  if (storedSort) sortBy.value = storedSort;
  void loadSessionList();
});

const activeSessionId = computed(() => {
  const sid = route.params.sid;
  return typeof sid === 'string' && sid ? sid : undefined;
});
watch(
  activeSessionId,
  async sid => {
    currentSessionId.value = sid;
    if (sid) await ensureSessionCharacter(sid);
  },
  { immediate: true }
);
</script>
