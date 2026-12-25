<template>
  <div
    class="flex flex-col gap-2 rounded-lg border border-gray-100 p-3 dark:border-gray-800"
    data-test="model-caps">
    <div class="flex flex-wrap items-start justify-between gap-3">
      <div class="min-w-0">
        <p class="m-0 text-sm font-semibold text-gray-700 dark:text-gray-200">
          {{ t('config.modelCaps.title') }}
        </p>
        <p class="m-0 mt-1 text-xs text-gray-500 dark:text-gray-400">
          {{ t('config.modelCaps.hint') }}
        </p>
      </div>
      <Button
        v-if="entries.length"
        :label="t('config.modelCaps.clearAll')"
        icon="pi pi-trash"
        size="small"
        text
        severity="secondary"
        :loading="busy"
        data-test="model-caps-clear-all"
        @click="onClearAll" />
    </div>

    <p
      v-if="error"
      class="m-0 text-xs text-red-600 dark:text-red-400">
      {{ error }}
    </p>
    <p
      v-else-if="loading"
      class="m-0 text-xs text-gray-400 dark:text-gray-500">
      {{ t('config.modelCaps.loading') }}
    </p>
    <p
      v-else-if="entries.length === 0"
      class="m-0 text-xs text-gray-400 dark:text-gray-500">
      {{ t('config.modelCaps.empty') }}
    </p>

    <div
      v-for="entry in entries"
      :key="`${entry.provider}/${entry.model}`"
      class="flex items-start justify-between gap-3 rounded-md bg-gray-50 p-2 dark:bg-gray-900/40"
      data-test="model-caps-row">
      <div class="min-w-0">
        <p class="m-0 break-all font-mono text-xs text-gray-700 dark:text-gray-200">
          {{ entry.provider }}/{{ entry.model }}
        </p>
        <p class="m-0 mt-0.5 text-[11px] text-gray-500 dark:text-gray-400">
          {{
            t('config.modelCaps.level', {
              stored: entry.level,
              effective: entry.effective_level
            })
          }}
        </p>
        <p
          v-if="entry.reason"
          class="m-0 mt-1 break-words text-[11px] text-gray-400 dark:text-gray-500">
          {{ entry.reason }}
        </p>
      </div>
      <Button
        icon="pi pi-trash"
        text
        size="small"
        severity="danger"
        :aria-label="t('config.modelCaps.clearOne')"
        :disabled="busy"
        data-test="model-caps-clear-one"
        @click="onClear(entry)" />
    </div>
  </div>
</template>

<script lang="ts" setup>
import { useI18n } from 'vue-i18n';
import messages from '@/i18n/locales/components/ModelCapsSection.json';
import type { ModelCapEntry } from '@/composables/model-caps';

const { t } = useI18n({ useScope: 'local', messages });

const entries = ref<ModelCapEntry[]>([]);
const loading = ref(true);
const busy = ref(false);
const error = ref('');

async function load(): Promise<void> {
  loading.value = true;
  try {
    entries.value = await readModelCaps();
    error.value = '';
  } catch {
    error.value = t('config.modelCaps.loadFailed');
  } finally {
    loading.value = false;
  }
}

async function applyClear(ok: boolean): Promise<void> {
  if (!ok) {
    error.value = t('config.modelCaps.clearFailed');
    return;
  }
  await load();
}

async function onClear(entry: ModelCapEntry): Promise<void> {
  busy.value = true;
  try {
    await applyClear(await clearModelCap(entry.provider, entry.model));
  } finally {
    busy.value = false;
  }
}

async function onClearAll(): Promise<void> {
  busy.value = true;
  try {
    await applyClear(await clearAllModelCaps());
  } finally {
    busy.value = false;
  }
}

onMounted(load);
</script>
