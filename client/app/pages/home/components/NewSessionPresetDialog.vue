<template>
  <Dialog
    v-model:visible="visible"
    :header="t('personaPreset.selectTitle')"
    :modal="true"
    :closable="!creating"
    :closeOnEscape="!creating"
    :dismissableMask="false"
    :style="{ width: '420px' }"
    data-test="new-session-dialog">
    <div class="flex flex-col gap-3">
      <p class="wb-dialog-start m-0 text-xs text-gray-500 dark:text-gray-400" tabindex="-1" autofocus>
        {{ t('personaPreset.selectHint') }}
      </p>
      <div
        class="flex max-h-[46vh] flex-col gap-1 overflow-y-auto"
        data-test="new-session-preset-list">
        <div
          v-for="entry in entries"
          :key="entry.id"
          role="button"
          tabindex="0"
          class="flex cursor-pointer items-center justify-between gap-2 rounded-lg border border-solid border-gray-light px-3 py-2 text-sm transition-colors dark:border-[#555]"
          :class="selectedId === entry.id ? 'bg-theme-main/10' : 'hover:bg-gray-100 dark:hover:bg-gray-700'"
          :data-test="`new-session-preset-option-${entry.id}`"
          :aria-pressed="selectedId === entry.id"
          @keydown.enter.prevent="selectedId = entry.id"
          @keydown.space.prevent="selectedId = entry.id"
          @click="selectedId = entry.id">
          <span class="flex min-w-0 items-center gap-1.5 text-theme-main">
            <i
              v-if="selectedId === entry.id"
              class="pi pi-check text-xs"
              aria-hidden="true"></i>
            <span class="truncate">{{ entryName(entry, t) }}</span>
          </span>
          <span
            v-if="entry.badgeKey"
            class="shrink-0 rounded-full bg-gray-200 px-2 py-0.5 text-xs text-gray-600 dark:bg-gray-700 dark:text-gray-300">
            {{ t(entry.badgeKey) }}
          </span>
        </div>
      </div>
    </div>
    <template #footer>
      <div class="flex justify-end gap-2">
        <Button
          :label="t('config.cancel')"
          severity="secondary"
          :disabled="creating"
          @click="visible = false" />
        <Button
          :label="t('personaPreset.create')"
          :loading="creating"
          :disabled="!selectedId || creating"
          data-test="new-session-confirm"
          @click="confirm" />
      </div>
    </template>
  </Dialog>
</template>

<script lang="ts" setup>
import { computed, ref, watch } from 'vue';
import type { PresetEntry } from '~/composables/persona-catalog';
import { describeError } from '~/utils/describe-error';
import { useI18n } from 'vue-i18n';
import { ensureSessionCharacter } from './SessionSidebar.vue';
import { logUtil } from '~/utils/log';

const { t, locale } = useI18n();

/** Open state, driven by the shell (`pages/home/index.vue`). */
const visible = defineModel<boolean>('visible', { required: true });

const router = useRouter();
/** Locale-aware path builder (`/home/<sid>` under the active locale). */
const localePath = useLocalePath();

/** The saved presets (shared singleton); built-ins are no longer offered here. */
const { presets, refresh } = usePersonaPresets();

/** The agent-config store: its catalogue feeds the apply path. */
const agentStore = useAgentConfigStore();

/** Offer the default persona when there are no saved presets. */
const entries = computed(() => {
  const saved = catalogEntries(presets.value).filter(entry => !entry.builtin);
  return saved.length ? saved : [defaultPresetEntry()];
});

/** Chosen saved-preset id (first one preselected; empty when there are none). */
const selectedId = ref<string>('');

/** True while the preset is being applied / the session created. */
const creating = ref(false);

/**
 * Create the session from one entry (the shared orchestration lives in
 * `createSessionFromPreset`, which the onboarding flow also calls) and navigate
 * to it. Both saved presets and the confirmed default use this,
 * so the apply-first ordering and the failure handling stay identical.
 *
 * The apply runs FIRST: the session locks its persona into the prompt snapshot
 * at the first build, so the files must already hold the preset when it starts.
 * A failed apply keeps the dialog open — a session created without its preset
 * would silently run the previous persona.
 */
const createWith = async (entry: PresetEntry) => {
  if (creating.value) return;
  creating.value = true;
  try {
    await agentStore.loadCatalog();
    await createSessionFromPreset(entry, {
      locale: locale.value,
      t,
      router,
      localePath,
      ensureCharacter: ensureSessionCharacter
    });
    visible.value = false;
  } catch (e) {
    logUtil.e('[NewSessionPresetDialog] Failed to create the session:', e);
    const detail = describeError(e);
    toastError(detail ? `${t('personaPreset.applyFailed')} (${detail})` : t('personaPreset.applyFailed'));
  } finally {
    creating.value = false;
  }
};

/** Confirm: create from the selected saved preset. */
const confirm = async () => {
  const entry = entries.value.find(candidate => candidate.id === selectedId.value);
  if (entry) await createWith(entry);
};

watch(
  visible,
  async (open, _, onCleanup) => {
    if (!open) return;
    let cancelled = false;
    onCleanup(() => {
      cancelled = true;
    });
    selectedId.value = '';
    await refresh();
    if (!cancelled) selectedId.value = entries.value[0]?.id ?? '';
  },
  { immediate: true }
);
</script>
