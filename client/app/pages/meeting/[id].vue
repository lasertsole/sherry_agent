<template>
  <div
    class="meeting-page relative flex flex-col flex-1 min-h-0"
    data-test="meeting-page">
    <!-- TitleBar comes from the default layout (S4 patch). -->
    <header class="flex items-center gap-3 px-4 py-2 border-b border-solid border-gray-light dark:border-gray-dark">
      <Button
        icon="pi pi-arrow-left"
        text
        :aria-label="t('meetings.back')"
        data-test="meeting-back"
        @click="goBack" />
      <div class="min-w-0">
        <h1 class="font-medium truncate">{{ store.currentMeeting?.topic ?? meetingId }}</h1>
        <p class="text-xs text-gray-400">
          {{ t(`meetings.status.${store.currentMeeting?.status ?? 'in_progress'}`) }} · {{ t('meetings.iteration') }}
          {{ store.currentMeeting?.iteration_count ?? 0 }}/40
        </p>
        <span
          class="inline-block rounded px-1.5 py-0.5 text-[11px]"
          :class="store.useMock ? 'bg-amber-100 text-amber-700' : 'bg-green-100 text-green-700'"
          data-test="meeting-mode-badge">
          {{ store.useMock ? t('meetings.modeDemo') : t('meetings.modeReal') }}
        </span>
      </div>
      <div class="ml-auto flex gap-2">
        <Button
          :label="t('meetings.confirmEnd')"
          size="small"
          severity="danger"
          data-test="meeting-confirm-end"
          @click="onConfirmEnd" />
        <Button
          :label="t('meetings.execute')"
          size="small"
          data-test="meeting-execute"
          @click="onExecute" />
      </div>
    </header>

    <div
      v-if="store.error"
      class="flex items-center gap-2 px-4 py-2 text-sm text-red-500 border-b border-solid border-gray-light dark:border-gray-dark"
      data-test="meeting-error">
      <span class="min-w-0 truncate">{{ store.error }}</span>
      <Button
        :label="t('common.retry')"
        size="small"
        text
        data-test="meeting-retry"
        @click="loadMeeting(meetingId)" />
      <Button
        :label="t('meetings.back')"
        size="small"
        text
        data-test="meeting-error-back"
        @click="goBack" />
    </div>

    <div class="flex flex-1 min-h-0">
      <!-- Expert history rail + execution plan -->
      <aside class="w-56 shrink-0 border-r border-solid border-gray-light dark:border-gray-dark p-3 overflow-y-auto">
        <h2 class="text-sm font-medium mb-2">{{ t('meetings.participants') }}</h2>
        <ul
          class="space-y-1 text-sm"
          data-test="meeting-participants">
          <li
            v-if="store.orderedParticipants.length === 0"
            class="text-gray-400">
            {{ t('meetings.emptyParticipants') }}
          </li>
          <li
            v-for="participant in store.orderedParticipants"
            :key="participant.agent_id">
            <button
              type="button"
              class="w-full text-left flex items-center gap-2 rounded px-1 py-1 hover:bg-gray-100 dark:hover:bg-gray-800"
              :class="expertFilter === participant.agent_id ? 'text-theme-main font-medium' : 'text-gray-500'"
              :data-test="'meeting-expert-' + participant.agent_id"
              @click="openExpert(participant.agent_id)">
              <i class="pi pi-user" />
              <span class="truncate">{{ participant.name }}</span>
              <span class="ml-auto text-xs text-gray-400">
                {{ store.messagesForSpeaker(participant.agent_id).length }}
              </span>
            </button>
          </li>
        </ul>
        <div class="mt-4">
          <h2 class="text-sm font-medium mb-2">{{ t('meetings.executionPlan') }}</h2>
          <ul
            class="space-y-1 text-sm text-gray-500"
            data-test="meeting-phases">
            <li
              v-for="phase in store.executionPlan?.phases ?? []"
              :key="phase.id"
              class="flex items-center gap-2">
              <i :class="phase.prerequisites.length ? 'pi pi-check-circle' : 'pi pi-clock'" />
              <span class="truncate">{{ phase.id }}</span>
            </li>
          </ul>
        </div>
        <p
          v-if="store.currentSpeakerId"
          class="mt-3 text-xs text-theme-main"
          data-test="meeting-current-speaker">
          {{ t('meetings.speaking') }}: {{ store.currentSpeakerId }}
        </p>
        <div
          v-if="store.finalSummary"
          class="mt-3 text-xs"
          data-test="meeting-summary-draft">
          <h2 class="font-medium mb-1">{{ t('meetings.conclusion') }}</h2>
          <p class="text-gray-500">{{ store.finalSummary }}</p>
        </div>
      </aside>

      <!-- Message stream (global timeline, optionally filtered to one expert) -->
      <section class="flex-1 min-w-0 flex flex-col">
        <div
          v-if="expertFilter"
          class="px-4 py-2 text-xs flex items-center gap-2 border-b border-solid border-gray-light dark:border-gray-dark"
          data-test="meeting-expert-filter">
          <span>{{ t('meetings.filteredBy') }}: {{ activeExpertName }}</span>
          <span class="text-gray-400">{{ visibleMessages.length }} / {{ store.messages.length }}</span>
          <button
            type="button"
            class="ml-auto text-theme-main"
            data-test="meeting-filter-clear"
            @click="closeExpert">
            {{ t('common.clear') }}
          </button>
        </div>
        <div
          ref="streamRef"
          class="flex-1 overflow-y-auto p-4 space-y-4"
          data-test="meeting-stream">
          <MessageBubble
            v-for="msg in visibleMessages"
            :key="msg.sequence"
            :content="msg.content"
            :speaker-name="msg.speaker_name"
            :speaker-kind="msg.speaker_kind"
            :role-badge="roleBadgeOf(msg)"
            :thinking="msg.thinking_md"
            :bubble-class="
              msg.speaker_kind === 'host'
                ? 'meeting-host'
                : msg.speaker_kind === 'user'
                  ? 'meeting-user'
                  : 'meeting-agent'
            "
            :class="msg.speaker_kind === 'agent' ? 'cursor-pointer' : ''"
            data-test="meeting-message"
            @click="msg.speaker_kind === 'agent' && openExpert(msg.speaker_id)" />
          <div
            v-if="visibleMessages.length === 0"
            class="text-center text-gray-400 py-8"
            data-test="meeting-empty-stream">
            {{ t('meetings.emptyStream') }}
          </div>
        </div>
        <div
          v-if="store.pendingQuestion"
          class="px-3 py-2 text-sm text-theme-main"
          data-test="meeting-ask-user">
          {{ t('meetings.askUser') }}: {{ store.pendingQuestion }}
        </div>
        <div class="border-t border-solid border-gray-light dark:border-gray-dark p-3 flex gap-2">
          <InputText
            v-model="interruptText"
            class="flex-1"
            :placeholder="t('meetings.interruptPlaceholder')"
            data-test="meeting-interrupt-input"
            @keyup.enter="sendInterrupt" />
          <Button
            :label="t('meetings.interrupt')"
            :disabled="!interruptText.trim()"
            data-test="meeting-interrupt-send"
            @click="sendInterrupt" />
        </div>
      </section>
    </div>

    <!-- Expert drill-down: the expert's own ordered meeting transcript. The
         child-session chat is opened through the shared expertSession panel. -->
    <aside
      v-if="expertFilter"
      class="absolute right-0 top-0 h-full w-96 max-w-full z-20 bg-white dark:bg-gray-900 border-l border-solid border-gray-light dark:border-gray-dark p-4 overflow-y-auto shadow-lg"
      role="dialog"
      aria-modal="true"
      data-test="expert-session-drawer">
      <div class="flex items-center gap-2 mb-3">
        <h2
          class="font-medium"
          data-test="expert-session-title">
          {{ activeExpertName }}
        </h2>
        <Button
          icon="pi pi-times"
          text
          :aria-label="t('common.close')"
          data-test="expert-session-close"
          class="ml-auto"
          @click="closeExpert" />
      </div>
      <p
        class="text-xs text-gray-500 mb-3"
        data-test="expert-session-source">
        {{ t('meetings.expertTranscriptSource') }}
      </p>
      <div data-test="expert-session-transcript">
        <ExpertSessionPanel :payload="{ expertName: expertFilter }" />
      </div>
    </aside>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRoute } from 'vue-router';
import { useMeetingStore, type MeetingMessage } from '@/stores/meeting';
import MessageBubble from '@/components/chat/MessageBubble.vue';
import ExpertSessionPanel from '@/pages/home/components/ExpertSessionPanel.vue';

definePageMeta({ layout: 'default' });

const { t } = useI18n();
const route = useRoute();
const router = useRouter();
const store = useMeetingStore();
const meetingId = ref(String(route.params.id ?? ''));
const interruptText = ref('');
const streamRef = ref<HTMLElement | null>(null);
/** Null = global timeline; otherwise the speaker whose transcript is on screen. */
const expertFilter = ref<string | null>(null);

const visibleMessages = computed<MeetingMessage[]>(() =>
  expertFilter.value ? store.messagesForSpeaker(expertFilter.value) : store.orderedMessages
);
const activeExpertName = computed(() => {
  const id = expertFilter.value;
  if (!id) return '';
  return (
    store.orderedParticipants.find(participant => participant.agent_id === id)?.name ||
    store.messagesForSpeaker(id).at(-1)?.speaker_name ||
    id
  );
});

function roleBadgeOf(message: MeetingMessage): string | undefined {
  if (message.message_role === 'summary') return t('meetings.roleSummary');
  if (message.message_role === 'inquiry') return t('meetings.roleInquiry');
  if (message.speaker_kind === 'host') return t('meetings.roleHost');
  return undefined;
}

const confirm = useConfirm();

/**
 * Keep the selected expert in the URL so a drill-down can be shared/reloaded.
 * @param speakerId
 */
function setExpertQuery(speakerId: string | null): void {
  const query = { ...route.query };
  if (speakerId) query.expert = speakerId;
  else delete query.expert;
  void router.replace({ query });
}

function openExpert(speakerId: string): void {
  if (!speakerId) return;
  expertFilter.value = speakerId;
  setExpertQuery(speakerId);
}
function closeExpert(): void {
  expertFilter.value = null;
  setExpertQuery(null);
}

/** Ending a meeting is destructive: require an explicit confirmation. */
function onConfirmEnd(): void {
  confirm.require({
    header: t('meetings.confirmEnd'),
    message: t('meetings.confirmEndHint'),
    acceptProps: { label: t('meetings.confirmEnd'), severity: 'danger' },
    rejectProps: { label: t('common.cancel'), severity: 'secondary' },
    accept: () => void store.confirmEnd()
  });
}

watch(
  () => route.query?.expert,
  next => {
    const speakerId = typeof next === 'string' ? next : '';
    if (speakerId !== expertFilter.value) expertFilter.value = speakerId || null;
  }
);

// Live meeting stream. Disabled while the store is in mock mode so the page
// stays navigable without a backend; every known frame is delegated to the
// store's handleFrame (including the `ready` full snapshot on reconnect).
let ws: WsConnection | null = null;
const onMeetingFrame = createWsMessageHandler<Record<string, unknown>>({
  ready: frame => store.handleFrame(frame),
  meeting_speaker_changed: frame => store.handleFrame(frame),
  meeting_message_delta: frame => store.handleFrame(frame),
  meeting_message_completed: frame => store.handleFrame(frame),
  meeting_thinking_delta: frame => store.handleFrame(frame),
  meeting_ask_user: frame => store.handleFrame(frame),
  meeting_summary_draft: frame => store.handleFrame(frame)
});

/**
 * Connect the live meeting stream for one meeting.
 * @param id Meeting id to subscribe to.
 */
function connectWs(id: string): void {
  if (store.useMock || !id) return;
  ws?.dispose();
  ws = new WsConnection({
    url: () =>
      appendWsTicket(
        withGatewayToken(`${WS_BASE_URL}/meetings/ws?meeting_id=${encodeURIComponent(id)}&session_id=default`)
      ),
    beforeConnect: prepareWsTicket,
    reconnectDelayMs: 3000,
    onFrame: event => onMeetingFrame(event)
  });
  ws.connect();
}

/**
 * Load one meeting from scratch; shared by mount and route-id changes.
 * @param id Meeting id from the route.
 */
function loadMeeting(id: string): void {
  meetingId.value = id;
  void store.openMeeting(id);
  connectWs(id);
}

function goBack(): void {
  void router.push('/home');
}

async function sendInterrupt(): Promise<void> {
  if (!interruptText.value.trim()) return;
  const content = interruptText.value;
  interruptText.value = '';
  await store.interrupt(content);
  await nextTick();
  scrollToBottom();
}

function onExecute(): void {
  void store.execute();
  goBack();
}

function scrollToBottom(): void {
  const el = streamRef.value;
  if (el) el.scrollTop = el.scrollHeight;
}

watch(
  () => store.messages.length,
  () => void nextTick().then(scrollToBottom)
);

// Nuxt reuses this SFC when only :id changes. Without an explicit reset the
// previous meeting's transcript, plan and conclusion bleed into the new one.
watch(
  () => route.params.id,
  next => {
    ws?.dispose();
    ws = null;
    store.closeMeeting();
    expertFilter.value = null;
    setExpertQuery(null);
    interruptText.value = '';
    loadMeeting(String(next ?? ''));
  }
);

onMounted(() => {
  const queryExpert = String(route.query?.expert ?? '');
  if (queryExpert) expertFilter.value = queryExpert;
  loadMeeting(meetingId.value);
});
onBeforeUnmount(() => {
  ws?.dispose();
  ws = null;
  store.closeMeeting();
});
</script>
