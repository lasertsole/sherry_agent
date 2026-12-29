<template>
  <div class="wb-agent @container flex h-full flex-col gap-4 p-4 text-theme-main">
    <header class="flex items-center justify-between">
      <div>
        <h1 class="m-0 text-lg font-semibold">{{ t('superagent.title') }}</h1>
        <p class="m-0 text-xs text-gray-500">{{ t('superagent.subtitle') }}</p>
      </div>
      <span
        class="rounded px-2 py-1 text-xs"
        :class="
          error
            ? 'bg-red-100 text-red-700 dark:bg-red-950 dark:text-red-300'
            : 'bg-green-100 text-green-700 dark:bg-green-950 dark:text-green-300'
        "
        data-test="superagent-status">
        {{
          error || (!state ? t('workbench.loading') : state.paused ? t('superagent.paused') : t('superagent.healthy'))
        }}
      </span>
    </header>

    <!-- Operator console: run history + one run's full chat / ledger / summary -->
    <section
      class="grid min-h-0 flex-1 grid-cols-1 gap-4 @min-[780px]:grid-cols-[280px_1fr]"
      data-test="superagent-run-console">
      <aside
        class="flex min-h-0 flex-col rounded border border-gray-200 p-3 dark:border-gray-700"
        data-test="superagent-history-rail">
        <div class="mb-2 flex items-center justify-between gap-2">
          <h2 class="m-0 text-sm font-semibold">{{ t('superagent.runConsole.history') }}</h2>
          <span class="text-xs text-gray-400">{{ history.orderedRuns.value.length }}</span>
        </div>
        <input
          v-model="keyword"
          class="mb-2 w-full rounded border border-gray-200 px-2 py-1 text-xs dark:border-gray-700 dark:bg-transparent"
          :placeholder="t('superagent.runConsole.search')"
          data-test="superagent-history-search" />
        <ul
          class="min-h-0 flex-1 space-y-1 overflow-y-auto"
          data-test="superagent-history-list">
          <li
            v-for="run in visibleRuns"
            :key="run.run_id"
            :data-test="`superagent-run-${run.run_id}`">
            <button
              type="button"
              class="w-full rounded border px-2 py-2 text-left text-xs"
              :class="
                history.selectedRun.value?.run_id === run.run_id
                  ? 'border-theme-main bg-theme-main/10 text-theme-main'
                  : 'border-gray-200 dark:border-gray-700'
              "
              data-test="superagent-run-select"
              @click="selectRunId(run.run_id)">
              <span class="block truncate font-medium">{{ run.label || run.task }}</span>
              <span class="block truncate text-gray-400">{{ run.agent_id || run.role || 'unknown' }}</span>
              <span class="mt-1 flex items-center gap-2 text-[11px] text-gray-400">
                <span
                  class="rounded px-1"
                  :class="
                    run.active
                      ? 'bg-blue-100 text-blue-700 dark:bg-blue-950 dark:text-blue-300'
                      : 'bg-gray-100 text-gray-600 dark:bg-gray-800 dark:text-gray-300'
                  "
                  >{{ run.execution.status }}</span
                >
                <span>{{ formatTime(run.startedAt) }}</span>
                <span v-if="run.endedAt">· {{ durationOf(run) }}</span>
              </span>
            </button>
          </li>
        </ul>
        <p
          v-if="filteredRuns.length === 0"
          class="py-4 text-center text-xs text-gray-400"
          data-test="superagent-runs-empty">
          {{ t('superagent.runConsole.empty') }}
        </p>
        <button
          v-if="visibleRuns.length < filteredRuns.length"
          type="button"
          class="mt-2 rounded border border-gray-200 px-2 py-1 text-xs dark:border-gray-700"
          data-test="superagent-load-more"
          @click="loadMore">
          {{ t('superagent.runConsole.loadMore') }} ({{ filteredRuns.length - visibleRuns.length }})
        </button>
      </aside>

      <section
        class="flex min-h-0 flex-col rounded border border-gray-200 p-3 dark:border-gray-700"
        data-test="superagent-run-detail">
        <template v-if="history.selectedRun.value">
          <header class="mb-2 border-b border-solid border-gray-200 pb-2 dark:border-gray-700">
            <h2
              class="m-0 text-sm font-semibold"
              data-test="superagent-detail-title">
              {{ history.selectedRun.value.label || history.selectedRun.value.task }}
            </h2>
            <p
              class="m-0 mt-1 text-xs text-gray-400"
              data-test="superagent-detail-meta">
              {{ history.selectedRun.value.run_id }} · {{ history.selectedRun.value.child_session_key }} ·
              {{ history.selectedRun.value.execution.status }}
            </p>
          </header>

          <nav
            class="mb-2 flex flex-wrap gap-2 text-xs"
            data-test="superagent-detail-tabs">
            <button
              v-for="detail in detailTabs"
              :key="detail"
              type="button"
              class="rounded border px-2 py-1"
              :class="
                detailTab === detail
                  ? 'border-theme-main bg-theme-main/10 text-theme-main'
                  : 'border-gray-200 dark:border-gray-700'
              "
              :data-test="`superagent-detail-tab-${detail}`"
              @click="detailTab = detail">
              {{ t(`superagent.runConsole.${detail}`) }}
            </button>
          </nav>

          <div
            class="min-h-0 flex-1 overflow-y-auto"
            data-test="superagent-detail-body">
            <div
              v-if="detailTab === 'chat'"
              data-test="superagent-detail-chat">
              <p
                v-if="history.chatStatus.value === 'loading'"
                class="text-xs text-gray-400">
                {{ t('superagent.runConsole.loadingChat') }}
              </p>
              <p
                v-else-if="history.chatStatus.value === 'error'"
                class="text-xs text-red-500"
                data-test="superagent-detail-chat-error">
                {{ history.chatError.value }}
                <button
                  type="button"
                  class="underline"
                  @click="reloadChat">
                  {{ t('common.retry') }}
                </button>
              </p>
              <p
                v-else-if="history.chatStatus.value === 'empty'"
                class="text-xs text-gray-400"
                data-test="superagent-detail-chat-empty">
                {{ t('superagent.runConsole.emptyChat') }}
              </p>
              <div
                v-else
                class="space-y-2">
                <div
                  v-for="message in history.chat.value"
                  :key="message.order"
                  class="rounded bg-gray-50 px-2 py-1 text-xs dark:bg-gray-900"
                  data-test="superagent-detail-chat-message">
                  <span class="mr-2 font-medium">{{ message.role }}</span
                  >{{ message.content }}
                </div>
              </div>
            </div>

            <div
              v-else-if="detailTab === 'trajectory'"
              data-test="superagent-detail-trajectory">
              <SubagentTrajectory :session-id="history.selectedRun.value.child_session_key" />
            </div>

            <div
              v-else-if="detailTab === 'summary'"
              data-test="superagent-detail-summary">
              <p class="m-0 text-xs">task: {{ history.selectedRun.value.task }}</p>
              <p class="m-0 text-xs">agent_id: {{ history.selectedRun.value.agent_id || '-' }}</p>
              <p class="m-0 text-xs">role: {{ history.selectedRun.value.role || '-' }}</p>
              <p class="m-0 text-xs">depth: {{ history.selectedRun.value.depth ?? '-' }}</p>
              <p class="m-0 text-xs">status: {{ history.selectedRun.value.execution.status }}</p>
              <p class="m-0 text-xs">delivery: {{ history.selectedRun.value.delivery.status }}</p>
              <p
                v-if="history.selectedRun.value.completion.result_text"
                class="m-0 mt-2 whitespace-pre-wrap text-xs">
                {{ history.selectedRun.value.completion.result_text }}
              </p>
            </div>

            <div
              v-else
              data-test="superagent-detail-steer">
              <textarea
                v-model="steerText"
                class="w-full rounded border border-gray-200 p-2 text-xs dark:border-gray-700 dark:bg-transparent"
                :disabled="!activity.isSteerable.value"
                :placeholder="t('superagent.runConsole.steerPlaceholder')"
                data-test="superagent-detail-steer-input" />
              <button
                type="button"
                class="mt-2 rounded border border-gray-200 px-2 py-1 text-xs dark:border-gray-700"
                :disabled="!activity.isSteerable.value || !steerText.trim()"
                data-test="superagent-detail-steer-send"
                @click="sendSteer">
                {{ t('superagent.runConsole.steer') }}
              </button>
              <p
                v-if="!activity.isSteerable.value"
                class="mt-2 text-xs text-gray-400"
                data-test="superagent-detail-steer-disabled">
                {{ t('superagent.runConsole.steerDisabled') }}
              </p>
            </div>
          </div>
        </template>
        <p
          v-else
          class="m-auto text-center text-xs text-gray-400"
          data-test="superagent-detail-empty">
          {{ t('superagent.runConsole.selectRun') }}
        </p>
      </section>
    </section>

    <nav
      class="flex flex-wrap gap-2 text-sm"
      data-test="superagent-tabs">
      <button
        v-for="tab in tabs"
        :key="tab"
        type="button"
        class="rounded border px-3 py-1"
        :class="
          active === tab
            ? 'border-theme-main bg-theme-main/10 text-theme-main'
            : 'border-gray-200 dark:border-gray-700 dark:text-gray-300'
        "
        :data-test="`superagent-tab-${tab}`"
        @click="active = tab">
        {{ t(`superagent.${tab}`) }}
      </button>
    </nav>

    <section
      class="min-h-0 flex-1 overflow-auto rounded border border-gray-200 p-3"
      data-test="superagent-panel">
      <pre class="m-0 whitespace-pre-wrap break-words text-xs">{{ JSON.stringify(payload, null, 2) }}</pre>
    </section>
  </div>
</template>

<script setup lang="ts">
import { computed, onActivated, onDeactivated, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import { describeError } from '@/utils/describe-error';
import { useI18n } from 'vue-i18n';
import SubagentTrajectory from '../home/components/SubagentTrajectory.vue';
// New composable; Nuxt's generated auto-import types only refresh on `nuxt prepare`.
// eslint-disable-next-line @typescript-eslint/no-restricted-imports
import { useSubagentHistory } from '@/composables/use-subagent-history';

type PanelState = {
  needs_attention?: string[];
  problems?: Record<string, unknown>;
  paused?: boolean;
  load?: Record<string, number>;
};

const PAGE_SIZE = 50;
const { t } = useI18n();
const route = useRoute();
const router = useRouter();
const tabs = ['overview', 'source', 'trigger', 'eval', 'execution', 'settings'] as const;
const detailTabs = ['chat', 'trajectory', 'summary', 'steer'] as const;
type Tab = (typeof tabs)[number];
type DetailTab = (typeof detailTabs)[number];
const active = ref<Tab>('overview');
const detailTab = ref<DetailTab>('chat');
const state = ref<PanelState | null>(null);
const settings = ref<Record<string, unknown> | null>(null);
const error = ref('');
const keyword = ref('');
const visibleCount = ref(PAGE_SIZE);
const steerText = ref('');
let timer: ReturnType<typeof setInterval> | undefined;

const history = useSubagentHistory();
const activity = useSubagentActivity(computed(() => history.selectedRun.value?.run_id ?? null));

const filteredRuns = computed(() => {
  const q = keyword.value.trim().toLowerCase();
  if (!q) return history.orderedRuns.value;
  return history.orderedRuns.value.filter(run =>
    [run.label, run.task, run.agent_id, run.role, run.run_id].some(value =>
      String(value ?? '')
        .toLowerCase()
        .includes(q)
    )
  );
});
/** Paged view: the rail renders 50 rows, then "load more" reveals the next batch. */
const visibleRuns = computed(() => filteredRuns.value.slice(0, visibleCount.value));

function loadMore(): void {
  visibleCount.value += PAGE_SIZE;
}

function formatTime(ms: number): string {
  if (!ms) return '-';
  return new Date(ms).toLocaleTimeString();
}
function durationOf(run: { startedAt: number; endedAt: number | null }): string {
  const end = run.endedAt ?? Date.now();
  const seconds = Math.max(0, Math.round((end - run.startedAt) / 1000));
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
}

/**
 * Select a run and keep the URL shareable/reloadable.
 * @param runId
 */
function selectRunId(runId: string): void {
  history.selectRun(runId);
  detailTab.value = 'chat';
  steerText.value = '';
  void history.loadChat(runId);
  void router.replace({ query: { ...route.query, runId } });
}

function reloadChat(): void {
  const runId = history.selectedRun.value?.run_id;
  if (runId) void history.loadChat(runId);
}

async function sendSteer(): Promise<void> {
  const text = steerText.value.trim();
  if (!text || !activity.isSteerable.value) return;
  steerText.value = '';
  await activity.steer(text);
}

const baseUrl = () => {
  const configured = (useRuntimeConfig().public as Record<string, unknown>).superagentUrl;
  return String(configured || 'http://127.0.0.1:3082').replace(/\/$/, '');
};

const request = async (path: string) => {
  const response = await fetch(`${baseUrl()}${path}`, {
    headers: { 'x-orchestrator-request': '1' },
    signal: AbortSignal.timeout(3000)
  });
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return response.json();
};

let polling = false;
const poll = async () => {
  if (polling) return;
  polling = true;
  try {
    state.value = (await request('/state')) as PanelState;
    error.value = '';
  } catch (e) {
    error.value = describeError(e);
  } finally {
    polling = false;
  }
};

const loadTab = async (tab: Tab) => {
  if (tab === 'settings') {
    try {
      settings.value = await request('/settings');
    } catch {
      // The state poll already surfaces the connection error.
    }
  }
};

watch(active, tab => void loadTab(tab));

const payload = computed(() => (active.value === 'settings' ? settings.value : state.value));

const queryRunId = computed(() => String(route.query?.runId ?? ''));
watch(
  queryRunId,
  runId => {
    if (runId) selectRunId(runId);
    else history.selectRun(null);
  },
  { immediate: true }
);
// The deep link may arrive before the local cache has been read.
watch(
  () => history.orderedRuns.value,
  () => {
    const runId = queryRunId.value;
    if (runId && !history.selectedRun.value) selectRunId(runId);
  }
);

function resume() {
  if (timer !== undefined) return;
  void poll();
  timer = setInterval(() => {
    if (!document.hidden) void poll();
  }, 2000);
}
function pause() {
  clearInterval(timer);
  timer = undefined;
}
onActivated(resume);
onDeactivated(pause);
onMounted(() => {
  resume();
  setupSubagentWs();
  void refreshFromCache();
});

onBeforeUnmount(pause);
</script>
