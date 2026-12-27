<template>
  <div
    class="meeting-list-panel flex flex-col h-full"
    data-test="meeting-list-panel">
    <small
      v-if="store.useMock"
      role="status"
      class="wb-demo"
      ><i
        class="pi pi-flask"
        aria-hidden="true" />
      {{ t('workbench.demo') }}</small
    >
    <div class="flex items-center justify-between px-3 py-2">
      <span class="font-medium">{{ t('nav.meetings') }}</span>
      <Button
        icon="pi pi-plus"
        size="small"
        data-test="meeting-create-open"
        :aria-label="t('meetings.create')"
        @click="showCreate = true" />
    </div>
    <div class="flex-1 overflow-y-auto px-3">
      <div
        v-if="store.error"
        class="flex items-center gap-2 py-2 text-xs text-red-500"
        data-test="meeting-load-error">
        <span class="min-w-0 truncate">{{ store.error }}</span>
        <button
          type="button"
          class="ml-auto shrink-0 text-theme-main"
          data-test="meeting-load-retry"
          @click="load">
          {{ t('common.retry') }}
        </button>
      </div>
      <div
        v-else-if="store.meetings.length === 0"
        class="text-center py-4 text-gray-400 dark:text-gray-500"
        data-test="meeting-empty">
        {{ t('meetings.empty') }}
      </div>
      <div
        v-else
        class="space-y-2">
        <ListItemCard
          v-for="meeting in store.meetings"
          :key="meeting.id"
          :icon="'pi pi-video'"
          :title="meeting.topic"
          :badges="[{ value: t(`meetings.status.${meeting.status}`), severity: statusSeverity(meeting.status) }]"
          :meta="[
            { value: `${meeting.participant_count} ${t('meetings.peopleSuffix')}` },
            { value: `${meeting.iteration_count}/40` }
          ]"
          data-test="meeting-card"
          @click="enterMeeting(meeting.id)" />
      </div>
    </div>
    <MeetingCreate
      v-if="showCreate"
      v-model:visible="showCreate"
      @created="onCreated" />
  </div>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { useMeetingStore, type MeetingStatus } from '@/stores/meeting';
import MeetingCreate from '../MeetingCreate.vue';
import ListItemCard from '@/components/ListItemCard.vue';

const { t } = useI18n();
const store = useMeetingStore();
const router = useRouter();
const showCreate = ref(false);

function statusSeverity(status: MeetingStatus): 'info' | 'warn' | 'success' | 'secondary' {
  switch (status) {
    case 'in_progress':
      return 'info';
    case 'waiting_user':
      return 'warn';
    case 'ended':
      return 'success';
    default:
      return 'secondary';
  }
}

function enterMeeting(id: string): void {
  void router.push(`/meeting/${id}`);
}
function onCreated(id: string): void {
  showCreate.value = false;
  enterMeeting(id);
}

/**
 * Load the list, then probe the live API. The shipped default is mock so the
 * panel renders without a backend; a successful probe is the ONLY path that
 * turns it off (mirroring the expert/team panels), which is what lets WS and the
 * real CRUD surface engage and the page's demo/live badge tell the truth.
 */
function load(): void {
  void store.loadMeetings().then(() => store.useBackend());
}

onMounted(load);
</script>
