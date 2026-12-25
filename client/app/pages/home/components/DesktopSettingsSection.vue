<template>
  <div
    class="flex flex-col gap-4"
    data-test="desktop-settings">
    <section class="flex flex-col gap-2 rounded-lg border border-solid border-gray-200 p-4 dark:border-gray-700">
      <label class="text-sm font-medium text-[#111827] dark:text-[#E5E7EB]">
        {{ t('config.desktop.closeBehavior') }}
      </label>
      <Select
        v-model="choice"
        :options="options"
        option-label="label"
        option-value="value"
        :disabled="!isDesktop"
        class="w-64 text-sm"
        data-test="desktop-close-behavior"
        @change="save" />
      <p class="m-0 text-xs text-gray-400 dark:text-gray-500">
        {{ t('config.desktop.closeBehaviorHint') }}
      </p>
      <p
        v-if="!isDesktop"
        class="m-0 text-xs text-amber-500">
        {{ t('config.desktop.desktopOnly') }}
      </p>
    </section>
  </div>
</template>

<script lang="ts" setup>
/**
 * Desktop-only preferences (System Config → Desktop).
 *
 * The close behaviour is an APP FLAG (Dexie + localStorage mirror), not a
 * backend setting: the window close is decided by the shell, and the value must
 * be readable before the backend is reachable. The same flag drives
 * `CloseToTrayDialog`, so this picker and the dialog never disagree.
 *
 * @module components/DesktopSettingsSection
 */
import { computed, onMounted, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import messages from '@/i18n/locales/components/DesktopSettingsSection.json';
// `getAppFlag` / `setAppFlag` are Nuxt auto-imports. `isTauri` is NOT: nested
// `app/composables/bridge/*` modules are outside Nuxt's composables scan, so it
// keeps an explicit value import (the only allowed exception to the rule).
// eslint-disable-next-line @typescript-eslint/no-restricted-imports
import { isTauri } from '~/composables/bridge/transport';

const { t } = useI18n({ useScope: 'local', messages });

const CLOSE_ACTION_FLAG = 'closeAction';
const isDesktop = isTauri();
const choice = ref<'ask' | 'tray' | 'exit'>('ask');

const options = computed(() => [
  { value: 'ask', label: t('config.desktop.closeAsk') },
  { value: 'tray', label: t('config.desktop.closeTray') },
  { value: 'exit', label: t('config.desktop.closeExit') }
]);

onMounted(async () => {
  const stored = await getAppFlag<string>(CLOSE_ACTION_FLAG);
  choice.value = stored === 'tray' || stored === 'exit' ? stored : 'ask';
});

/** Persist immediately (this section has no footer save button). */
async function save(): Promise<void> {
  await setAppFlag(CLOSE_ACTION_FLAG, choice.value);
}
</script>
