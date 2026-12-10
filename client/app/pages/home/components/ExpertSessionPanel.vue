<template>
  <div
    class="expert-session-panel p-4 overflow-y-auto h-full"
    data-test="expert-session-panel">
    <h3
      class="font-medium mb-2"
      data-test="expert-session-panel-title">
      {{ t('expertSession.title') }}：{{ expertName }}
    </h3>
    <p
      class="text-xs text-gray-500 dark:text-gray-400 mb-4"
      data-test="expert-session-panel-source">
      {{ t('expertSession.sourceHint') }}
    </p>

    <section
      class="mb-6"
      data-test="expert-session-meeting">
      <h4 class="text-sm font-medium mb-2">{{ t('expertSession.meetingTranscript') }}</h4>
      <div class="space-y-3">
        <MessageBubble
          v-for="message in meetingMessages"
          :key="message.sequence"
          :content="message.content"
          :speaker-name="message.speaker_name"
          :speaker-kind="message.speaker_kind"
          :thinking="message.thinking_md"
          data-test="expert-session-meeting-message" />
        <p
          v-if="meetingMessages.length === 0"
          class="text-xs text-gray-400 dark:text-gray-500"
          data-test="expert-session-meeting-empty">
          {{ t('expertSession.noMeetingTranscript') }}
        </p>
      </div>
    </section>

    <section data-test="expert-session-work">
      <h4 class="text-sm font-medium mb-2">{{ t('expertSession.workSessions') }}</h4>
      <p
        v-if="runs.length === 0"
        class="text-xs text-gray-400 dark:text-gray-500"
        data-test="expert-session-work-empty">
        {{ t('expertSession.noWorkSession') }}
      </p>
      <div
        v-else
        class="space-y-3">
        <button
          v-for="run in runs"
          :key="run.run_id"
          type="button"
          class="w-full text-left rounded border border-solid border-gray-light dark:border-gray-dark px-2 py-2"
          :class="selectedRunId === run.run_id ? 'text-theme-main' : ''"
          data-test="expert-session-run"
          @click="selectRun(run.run_id)">
          <span class="block truncate text-sm">{{ run.label || run.task }}</span>
          <span class="block text-xs text-gray-400 dark:text-gray-500"
            >{{ run.execution.status }} · {{ run.run_id }}</span
          >
        </button>

        <div
          v-if="selectedRunId"
          class="pt-2"
          data-test="expert-session-chat">
          <p
            v-if="history.chatStatus.value === 'loading'"
            class="text-xs text-gray-400 dark:text-gray-500"
            data-test="expert-session-chat-loading">
            {{ t('expertSession.loadingChat') }}
          </p>
          <p
            v-else-if="history.chatStatus.value === 'error'"
            class="text-xs text-red-500"
            data-test="expert-session-chat-error">
            {{ history.chatError.value }} ·
            <button
              type="button"
              class="underline"
              @click="reloadChat">
              {{ t('common.retry') }}
            </button>
          </p>
          <p
            v-else-if="history.chatStatus.value === 'empty'"
            class="text-xs text-gray-400 dark:text-gray-500"
            data-test="expert-session-chat-empty">
            {{ t('expertSession.emptyChat') }}
          </p>
          <div
            v-else
            class="space-y-2"
            data-test="expert-session-chat-messages">
            <div
              v-for="message in history.chat.value"
              :key="message.order"
              class="text-xs rounded px-2 py-1"
              :class="message.role === 'user' ? 'bg-gray-100 dark:bg-gray-800' : 'bg-gray-50 dark:bg-gray-900'"
              data-test="expert-session-chat-message">
              <span class="font-medium mr-2">{{ message.role }}</span
              >{{ message.content }}
            </div>
          </div>
        </div>
      </div>
    </section>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import MessageBubble from '@/components/chat/MessageBubble.vue';
import { useMeetingStore } from '@/stores/meeting';
// New composable; Nuxt's generated auto-import types only refresh on `nuxt prepare`.
// eslint-disable-next-line @typescript-eslint/no-restricted-imports
import { useSubagentHistory } from '@/composables/use-subagent-history';
import type { RightSidebarTabPayload } from '@/stores/right-sidebar';

const props = defineProps<{ payload?: RightSidebarTabPayload }>();
const { t } = useI18n();
const meetingStore = useMeetingStore();
const history = useSubagentHistory();

/** The panel is keyed by expertName; a speaker id may be used as a fallback. */
const expertName = computed(() => String(props.payload?.expertName ?? ''));
const meetingMessages = computed(() => (expertName.value ? meetingStore.messagesForSpeaker(expertName.value) : []));
const runs = computed(() =>
  history.orderedRuns.value.filter(
    run => run.agent_id === expertName.value || Boolean(run.label?.includes(expertName.value))
  )
);
const selectedRunId = ref<string | null>(null);

/**
 * Select a run as one atomic action. The earlier split (watcher assigns the
 * id, a later watcher loads the chat) silently skipped the FIRST run because
 * `runs`' immediate watcher ran before the `selectedRunId` watcher existed.
 * @param runId
 */
function selectRun(runId: string | null): void {
  selectedRunId.value = runId;
  history.selectRun(runId);
  if (runId) void history.loadChat(runId);
}

watch(
  runs,
  list => {
    if (!list.some(run => run.run_id === selectedRunId.value)) {
      selectRun(list[0]?.run_id ?? null);
    }
  },
  { immediate: true }
);

function reloadChat(): void {
  if (selectedRunId.value) void history.loadChat(selectedRunId.value);
}
</script>
