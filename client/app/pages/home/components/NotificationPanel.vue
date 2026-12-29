<template>
  <!-- Right-sidebar tab body: the push notifications — heartbeat / cron
       completions and the web-search backend downgrades. All state lives in the
       notification store (the unread badge keeps counting while this tab is
       closed), so the panel only renders and clears. -->
  <div
    class="flex h-full min-h-0 flex-col gap-2 p-4"
    data-test="notification-panel">
    <div class="min-h-0 flex-1 overflow-y-auto">
      <div
        v-if="store.list.length === 0"
        class="flex h-full flex-col items-center justify-center gap-2 text-center text-sm text-gray-400 dark:text-gray-500"
        data-test="notification-empty">
        <i class="pi pi-bell text-2xl opacity-60" />
        <span>{{ t('notification.empty') }}</span>
      </div>

      <div
        v-else
        class="flex flex-col gap-2">
        <div
          v-for="(item, index) in store.list"
          :key="index"
          class="flex items-start gap-2.5 rounded-lg border p-3"
          :class="SOURCE_STYLES[item.source].card"
          data-test="notification-item">
          <i :class="['pi mt-0.5 text-sm', SOURCE_STYLES[item.source].icon]" />
          <div class="min-w-0 flex-1">
            <div class="flex items-center gap-2">
              <span class="text-xs font-medium text-gray-500 dark:text-gray-400">
                {{ t(`notification.source.${item.source}`) }}
              </span>
              <span
                v-if="item.count > 1"
                class="rounded-full bg-red-500 px-1.5 py-0.5 text-[10px] leading-none text-white">
                {{ t('notification.merge.count', { count: item.count }) }}
              </span>
            </div>
            <p class="mt-1 whitespace-pre-wrap break-all text-sm text-gray-800 dark:text-gray-200">
              {{ item.content }}
            </p>
            <p class="mt-1 text-xs text-gray-400 dark:text-gray-500">
              {{ item.time }}
            </p>
          </div>
        </div>
      </div>
    </div>

    <div
      v-if="store.list.length > 0"
      class="flex shrink-0 justify-end border-t border-solid border-gray-200 pt-2 dark:border-gray-700">
      <Button
        icon="pi pi-trash"
        :label="t('notification.clear')"
        size="small"
        severity="secondary"
        data-test="notification-clear"
        @click="store.clearAll()" />
    </div>
  </div>
</template>

<script lang="ts" setup>
import { onBeforeUnmount, onMounted } from 'vue';
import { useI18n } from 'vue-i18n';
import messages from '@/i18n/locales/components/NotificationPanel.json';
import type { NotificationItem } from '~/stores/notification';

const { t } = useI18n({ useScope: 'local', messages });

/** Card + icon styling per source (the label comes from i18n). */
const SOURCE_STYLES: Record<NotificationItem['source'], { card: string; icon: string }> = {
  heartbeat: {
    card: 'border-sky-200 bg-sky-50/60 dark:border-sky-800/60 dark:bg-sky-900/20',
    icon: 'pi-heart text-sky-500'
  },
  cron: {
    card: 'border-amber-200 bg-amber-50/60 dark:border-amber-800/60 dark:bg-amber-900/20',
    icon: 'pi-calendar-clock text-amber-500'
  },
  web_search: {
    card: 'border-violet-200 bg-violet-50/60 dark:border-violet-800/60 dark:bg-violet-900/20',
    icon: 'pi-globe text-violet-500'
  },
  load_gate: {
    card: 'border-orange-200 bg-orange-50/60 dark:border-orange-800/60 dark:bg-orange-900/20',
    icon: 'pi-gauge text-orange-500'
  }
};

/** Shared notification state (the same store the top-bar badge reads). */
const store = useNotificationStore();
store.subscribe();

// While this tab is on screen a push does not re-flag the list, and mounting it
// counts as reading: the badge zeroes as soon as the tab opens.
onMounted(() => store.setPanelVisible(true));
onBeforeUnmount(() => store.setPanelVisible(false));
</script>
