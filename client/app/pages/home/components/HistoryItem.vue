<template>
  <div
    :data-session-id="props.historyRecord.id"
    data-test="history-item"
    :class="[
      'flex h-8 cursor-pointer items-center gap-1 rounded-md px-2 text-xs text-theme-main',
      'md:hover:bg-[#e4efff] md:dark:hover:bg-[#c1d6e5] dark:text-[#ccc]',
      { 'bg-[#c1d6e5]!': props.isActive, 'dark:bg-[#c1d6e5]/20!': props.isActive }
    ]"
    role="button"
    tabindex="0"
    @click="emits('chooseSession', props.historyRecord.id)"
    @contextmenu="onContextMenu"
    @keydown.enter.prevent="emits('chooseSession', props.historyRecord.id)"
    @keydown.space.prevent="emits('chooseSession', props.historyRecord.id)">
    <!-- Session type icon (S5): chat default, team, meeting. -->
    <i
      :class="typeIcon"
      class="shrink-0 text-[10px] text-gray-400 dark:text-gray-500"
      :title="typeLabel"
      :aria-label="typeLabel"
      data-test="session-type-icon" />
    <span
      v-if="sessionType === 'team' && (historyRecord.teamName || teamNameFromMeta)"
      class="shrink-0 rounded px-1 py-0.5 text-[10px] bg-blue-100 text-blue-700 dark:bg-blue-900/40 dark:text-blue-300"
      data-test="session-team-badge"
      >{{ historyRecord.teamName || teamNameFromMeta }}</span
    >
    <span
      v-if="sessionType === 'meeting' && (historyRecord.meetingTopic || meetingIdFromMeta)"
      class="shrink-0 rounded px-1 py-0.5 text-[10px] bg-amber-100 text-amber-700 dark:bg-amber-900/40 dark:text-amber-300"
      data-test="session-meeting-badge"
      >{{ historyRecord.meetingTopic || meetingIdFromMeta }}</span
    >
    <span
      class="min-w-0 flex-1 truncate"
      :class="props.historyRecord.renamed ? 'text-amber-600 dark:text-amber-400' : ''">
      {{ props.historyRecord?.title || t('history.newSession') }}
    </span>
    <!-- Branch mark: clicking jumps to the parent without selecting this row. -->
    <button
      v-if="props.historyRecord.parentSessionId"
      type="button"
      class="shrink-0 cursor-pointer text-gray-500 hover:text-blue-500 dark:text-gray-400"
      :aria-label="t('session.forkedFrom', { parent: parentTitle })"
      :title="t('session.forkedFrom', { parent: parentTitle })"
      data-test="session-fork-badge"
      @click.stop="emits('chooseSession', props.historyRecord.parentSessionId!)">
      <i class="pi pi-code-branch text-[10px]"></i>
    </button>
    <i
      v-if="props.pinned"
      class="pi pi-thumbtack shrink-0 text-[10px] text-theme-main"
      :title="t('history.pinnedLabel')"
      :aria-label="t('history.pinnedLabel')" />
    <span
      class="shrink-0 text-[10px] text-gray-400 dark:text-gray-500"
      data-test="session-relative-time"
      :title="formattedCreateTime"
      >{{ relativeTime }}</span
    >
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue';
import type { SessionRecord } from '../type';
import { useI18n } from 'vue-i18n';
import { formatCompactTimeString, relativeTimeParts } from '@/common/utils';

const { t } = useI18n();

interface Props {
  historyRecord: SessionRecord;
  isActive: boolean;
  /** Whether this row is pinned to the top of the session list. */
  pinned?: boolean;
}
const props = defineProps<Props>();

/** The parent's display name for the branch tooltip (id when the row is gone). */
const parentTitle = computed(() => props.historyRecord.parentTitle || props.historyRecord.parentSessionId || '');

/** Session type (S5): absent defaults to chat; metadata inference as fallback. */
const sessionType = computed<'chat' | 'team' | 'meeting'>(() => {
  if (props.historyRecord.type) return props.historyRecord.type;
  const meta = props.historyRecord as SessionRecord & { metadata?: Record<string, unknown> };
  if (meta.metadata?.team_name || meta.metadata?.meeting_id) {
    return meta.metadata.meeting_id ? 'meeting' : 'team';
  }
  return 'chat';
});
const typeIcon = computed(
  () => ({ chat: 'pi pi-comments', team: 'pi pi-users', meeting: 'pi pi-video' })[sessionType.value]
);
const typeLabel = computed(() => t(`session.type.${sessionType.value}`));
const teamNameFromMeta = computed(() => {
  const meta = props.historyRecord as SessionRecord & { metadata?: Record<string, unknown> };
  return typeof meta.metadata?.team_name === 'string' ? meta.metadata.team_name : '';
});
const meetingIdFromMeta = computed(() => {
  const meta = props.historyRecord as SessionRecord & { metadata?: Record<string, unknown> };
  return typeof meta.metadata?.meeting_id === 'string' ? meta.metadata.meeting_id : '';
});

const emits = defineEmits<{
  chooseSession: [id: string];
  contextMenu: [event: MouseEvent, id: string];
}>();

/** The absolute time stays as a hover tooltip; the row itself shows relative time only. */
const formattedCreateTime = computed(() => {
  const timeStr = props.historyRecord?.createTime;
  if (!timeStr) return '';
  const format = t('history.dateFormat') || 'YYYY-MM-DD HH:mm';
  return formatCompactTimeString(timeStr, format);
});

/**
 * Language-neutral time model -> localized suffix. Activity time is preferred
 * (the list is sorted by it) and creation time is the fallback for legacy rows.
 */
const relativeTime = computed(() => {
  const parts = relativeTimeParts(props.historyRecord.lastTime || props.historyRecord.createTime);
  if (!parts) return '';
  if (parts.kind === 'justNow') return t('history.timeJustNow');
  if (parts.kind === 'date') return new Date(parts.timestamp).toLocaleDateString();
  if (parts.kind === 'minutes') return t('history.timeMinutesAgo', { count: parts.count });
  if (parts.kind === 'hours') return t('history.timeHoursAgo', { count: parts.count });
  return t('history.timeDaysAgo', { count: parts.count });
});

/**
 * Right-click the row body: the parent owns one ContextMenu for the whole list.
 * @param event The row's contextmenu event.
 */
function onContextMenu(event: MouseEvent): void {
  const target = event.target as HTMLElement | null;
  if (target?.closest('input, textarea, select, [contenteditable="true"]')) return;
  event.preventDefault();
  event.stopPropagation();
  emits('contextMenu', event, props.historyRecord.id);
}
</script>
