<template>
  <div
    class="flex h-full min-h-0 flex-col"
    data-test="subagent-activity-panel">
    <div
      v-if="!run"
      class="m-auto flex flex-col items-center gap-1 px-6 text-center text-xs text-gray-400 dark:text-gray-500"
      data-test="subagent-activity-empty">
      <i class="pi pi-android text-lg" />
      <span>{{ t('subagentActivity.noRun') }}</span>
    </div>
    <template v-else>
      <!-- Header: identity, status and elapsed time for this run. -->
      <div
        class="flex shrink-0 flex-col gap-1 border-b border-solid border-gray-100 px-3 py-2 dark:border-gray-800"
        data-test="subagent-activity-header">
        <div class="flex items-center gap-2">
          <i class="pi pi-android text-sm text-theme-main" />
          <span class="min-w-0 flex-1 truncate text-sm font-semibold text-gray-700 dark:text-gray-200">
            {{ runTitle }}
          </span>
          <span
            class="shrink-0 rounded px-1.5 py-0.5 text-[10px] font-medium"
            :class="badgeClass(run)"
            data-test="subagent-activity-status">
            {{ statusLabel(run) }}
          </span>
          <span
            class="shrink-0 font-mono text-[11px] text-gray-400 dark:text-gray-500"
            data-test="subagent-activity-elapsed"
            :title="t('subagentActivity.elapsed')">
            {{ elapsedText }}
          </span>
        </div>
        <div class="flex flex-wrap items-center gap-x-3 gap-y-0.5 pl-6 text-[10px] text-gray-400 dark:text-gray-500">
          <span>{{ roleLabel(run) }}</span>
          <span>depth: {{ run.depth ?? 0 }}</span>
          <span class="truncate font-mono">{{ run.agent_id || run.run_id }}</span>
        </div>
      </div>

      <!-- Tabs: live timeline / run summary / steer instructions. -->
      <div
        class="flex shrink-0 items-center gap-1 border-b border-solid border-gray-100 px-2 py-1 dark:border-gray-800">
        <button
          v-for="tab in TABS"
          :key="tab"
          type="button"
          class="cursor-pointer rounded-full px-2.5 py-0.5 text-xs transition-colors"
          :class="
            activeTab === tab
              ? 'bg-[#c1d6e5] text-theme-main dark:bg-[#41556b]'
              : 'bg-gray-100 text-gray-500 hover:bg-gray-200 dark:bg-gray-800 dark:text-gray-400'
          "
          :data-test="`subagent-activity-tab-${tab}`"
          @click="activeTab = tab">
          {{ t(`subagentActivity.${tab}`) }}
        </button>
      </div>

      <!-- Live: the child session's trajectory timeline. -->
      <div
        v-if="activeTab === 'live'"
        class="min-h-0 flex-1 overflow-hidden"
        data-test="subagent-activity-live">
        <SubagentTrajectory :session-id="childSessionKey" />
      </div>

      <!-- Summary: the run's own record. -->
      <div
        v-else-if="activeTab === 'summary'"
        class="min-h-0 flex-1 overflow-y-auto p-3"
        data-test="subagent-activity-summary">
        <dl class="m-0 flex flex-col gap-1.5 text-xs">
          <div
            v-for="row in summaryRows"
            :key="row.label"
            class="flex gap-2">
            <dt class="w-24 shrink-0 text-gray-400 dark:text-gray-500">{{ row.label }}</dt>
            <dd
              class="m-0 min-w-0 flex-1 break-words text-gray-700 dark:text-gray-200"
              :class="row.mono ? 'font-mono' : ''">
              {{ row.value }}
            </dd>
          </div>
        </dl>
        <div class="mt-3 flex flex-col gap-1">
          <span class="text-xs text-gray-400 dark:text-gray-500">{{ t('subagentActivity.task') }}</span>
          <p class="m-0 whitespace-pre-wrap text-xs text-gray-700 dark:text-gray-200">{{ run.task || '—' }}</p>
        </div>
        <div class="mt-3 flex flex-col gap-1">
          <span class="text-xs text-gray-400 dark:text-gray-500">{{ t('subagentActivity.result') }}</span>
          <pre
            class="m-0 max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-gray-50 p-2 text-[11px] text-gray-700 dark:bg-gray-800 dark:text-gray-200"
            data-test="subagent-activity-result"
            >{{ resultText }}</pre>
        </div>
      </div>

      <!-- Steer: send new instructions to a live run. -->
      <div
        v-else
        class="flex min-h-0 flex-1 flex-col gap-2 p-3"
        data-test="subagent-activity-steer">
        <textarea
          v-model="steerDraft"
          rows="4"
          class="w-full resize-y rounded-lg border border-solid border-gray-light bg-transparent px-3 py-2 text-sm outline-none focus:border-theme-main disabled:cursor-not-allowed disabled:opacity-60 dark:border-gray-dark"
          :placeholder="t('subagentActivity.steerPlaceholder')"
          :disabled="!isSteerable || steering"
          data-test="subagent-activity-steer-input" />
        <p
          v-if="!isSteerable"
          class="m-0 text-[11px] text-amber-600 dark:text-amber-400"
          data-test="subagent-activity-steer-disabled">
          {{ t('subagentActivity.steerDisabled') }}
        </p>
        <div class="flex justify-end">
          <Button
            :label="t('subagentActivity.steerSend')"
            size="small"
            :loading="steering"
            :disabled="!isSteerable || steering || !steerDraft.trim()"
            data-test="subagent-activity-steer-send"
            @click="sendSteer" />
        </div>
      </div>
    </template>
  </div>
</template>

<script lang="ts" setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import messages from '@/i18n/locales/components/SubagentActivityPanel.json';
import dayjs from 'dayjs';
import SubagentTrajectory from './SubagentTrajectory.vue';
import { formatElapsed } from '~/common/utils';
import { isRunning } from '~/utils/subagent';

const props = defineProps<{
  /** The tab payload: `{ runId }` for this activity tab. */
  payload?: { runId?: string };
}>();

const { t } = useI18n({ useScope: 'local', messages });

const TABS = ['live', 'summary', 'steer'] as const;
type ActivityTab = (typeof TABS)[number];

const runId = computed<string | null>(() => props.payload?.runId ?? null);
const { run, childSessionKey, isSteerable, steer } = useSubagentActivity(runId);
const { badgeClass, statusLabel, roleLabel } = useSubagentTasks();

/** Which tab is on screen (the live timeline is the point of this panel). */
const activeTab = ref<ActivityTab>('live');
const steerDraft = ref('');
const steering = ref(false);

/** Ticking clock for the elapsed header (only while the run is alive). */
const now = ref(Date.now());
let ticker: ReturnType<typeof setInterval> | undefined;

const syncTicker = (): void => {
  const wanted = !!run.value && isRunning(run.value);
  if (wanted && !ticker) {
    ticker = setInterval(() => {
      now.value = Date.now();
    }, 1000);
  } else if (!wanted && ticker) {
    clearInterval(ticker);
    ticker = undefined;
  }
};
watch(() => (run.value ? isRunning(run.value) : false), syncTicker, { immediate: true });

/** Point the shared store at this run while the tab is open. */
watch(runId, id => useSubagentStore().setActiveActivityRun(id), { immediate: true });
onBeforeUnmount(() => {
  useSubagentStore().setActiveActivityRun(null);
  if (ticker) clearInterval(ticker);
});

/** Title: the run's label / task name, else the first task line. */
const runTitle = computed<string>(() => {
  const current = run.value;
  if (!current) return '';
  return current.label || current.task_name || (current.task ?? '').split('\n')[0]?.slice(0, 60) || current.run_id;
});

/** Elapsed for a live run; total duration for a finished one. */
const elapsedText = computed<string>(() => {
  const current = run.value;
  if (!current) return '';
  const started = current.execution.started_at;
  const ended = current.execution.ended_at;
  if (ended != null && started != null) return formatElapsed(started, Number(ended));
  return formatElapsed(started, now.value);
});

/**
 * Outcome / reasons read as an em dash when absent.
 * @param value
 */
const orDash = (value: unknown): string => {
  const text = value == null ? '' : String(value);
  return text || '—';
};

/**
 * Epoch ms → a readable local timestamp.
 * @param value
 */
const formatTime = (value: number | null | undefined): string =>
  value == null ? '—' : dayjs(Number(value)).format('YYYY-MM-DD HH:mm:ss');

/** The summary rows, in reading order. */
const summaryRows = computed<Array<{ label: string; value: string; mono?: boolean }>>(() => {
  const current = run.value;
  if (!current) return [];
  return [
    { label: t('subagentActivity.status'), value: statusLabel(current) },
    { label: t('subagentActivity.role'), value: roleLabel(current) },
    { label: t('subagentActivity.depth'), value: String(current.depth ?? 0) },
    { label: t('subagentActivity.agentId'), value: orDash(current.agent_id), mono: true },
    { label: t('subagentActivity.parent'), value: current.requester_session_key || '—', mono: true },
    { label: t('subagentActivity.started'), value: formatTime(current.execution.started_at) },
    { label: t('subagentActivity.ended'), value: formatTime(current.execution.ended_at) },
    { label: t('subagentActivity.outcome'), value: orDash(current.execution.outcome?.status) },
    { label: t('subagentActivity.endedReason'), value: orDash(current.ended_reason) },
    { label: t('subagentActivity.pauseReason'), value: orDash(current.pause_reason) },
    { label: t('subagentActivity.delivery'), value: orDash(current.delivery?.status) }
  ];
});

/** The completion result, bounded (the panel is a reader, not a dump). */
const resultText = computed<string>(() => {
  const text = run.value?.completion?.result_text ?? '';
  if (!text) return '—';
  return text.length > 4000 ? `${text.slice(0, 4000)}…` : text;
});

/** Send the typed instructions to the child agent. */
const sendSteer = async (): Promise<void> => {
  const text = steerDraft.value.trim();
  if (!text || !isSteerable.value || steering.value) return;
  steering.value = true;
  try {
    const ok = await steer(text);
    if (ok) {
      steerDraft.value = '';
      toastSuccess(t('subagentActivity.steerSent'));
    } else {
      toastError(t('subagentActivity.steerFailed'));
    }
  } catch {
    toastError(t('subagentActivity.steerFailed'));
  } finally {
    steering.value = false;
  }
};
</script>
