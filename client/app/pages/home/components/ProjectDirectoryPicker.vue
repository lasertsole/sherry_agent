<template>
  <!-- In-app folder dialog for the browser build (the desktop build uses the OS
       picker instead). It lists one level at a time through `GET /system/dirs`
       — directories only — and binds the folder you are STANDING IN, the same
       "navigate, then choose the current folder" shape as the system dialog. -->
  <Dialog
    v-model:visible="visible"
    :header="t('toolbar.projectDirectory.pickerTitle')"
    :modal="true"
    class="w-[min(94vw,34rem)]">
    <div class="flex flex-col gap-3">
      <div class="flex items-center gap-2">
        <Button
          icon="pi pi-arrow-up"
          size="small"
          text
          severity="secondary"
          :disabled="!level?.parent || loading"
          :title="t('toolbar.projectDirectory.pickerUp')"
          :aria-label="t('toolbar.projectDirectory.pickerUp')"
          data-test="dir-picker-up"
          @click="goUp" />
        <input
          v-model="address"
          class="dir-address"
          :aria-label="t('toolbar.projectDirectory.pickerAddress')"
          :placeholder="t('toolbar.projectDirectory.pickerAddress')"
          :disabled="loading || binding"
          data-test="dir-picker-path"
          @input="typedAddress = true"
          @keydown.enter.prevent="load(address.trim())" />
      </div>
      <select
        v-if="roots.length"
        class="dir-address"
        :aria-label="t('toolbar.projectDirectory.pickerLocations')"
        :disabled="loading || binding"
        :value="roots.includes(address) ? address : ''"
        @change="load(($event.target as HTMLSelectElement).value)">
        <option disabled value="">{{ t('toolbar.projectDirectory.pickerLocations') }}</option>
        <option v-for="root in roots" :key="root" :value="root">{{ root }}</option>
      </select>

      <div class="h-64 overflow-auto rounded border border-solid border-gray-100 p-1 dark:border-gray-700">
        <div
          v-if="loading"
          class="flex h-full items-center justify-center">
          <ProgressSpinner style="width: 1.5rem; height: 1.5rem" />
        </div>
        <p
          v-else-if="error"
          class="m-0 break-all px-2 py-1 text-xs text-red-500 dark:text-red-400"
          data-test="dir-picker-error">
          {{ error }}
        </p>
        <template v-else>
          <button
            v-for="entry in level?.entries ?? []"
            :key="entry.path"
            type="button"
            class="flex w-full items-center gap-2 rounded px-2 py-1 text-left text-sm hover:bg-gray-100 dark:hover:bg-gray-800"
            data-test="dir-picker-entry"
            :data-name="entry.name"
            @click="enter(entry)">
            <i class="pi pi-folder text-theme-main"></i>
            <span class="truncate">{{ entry.name }}</span>
          </button>
          <p
            v-if="!(level?.entries ?? []).length"
            class="m-0 px-2 py-1 text-xs text-gray-400 dark:text-gray-500"
            data-test="dir-picker-empty">
            {{ t('toolbar.projectDirectory.pickerEmpty') }}
          </p>
        </template>
      </div>

      <p
        v-if="level?.truncated"
        class="m-0 text-xs text-gray-400 dark:text-gray-500">
        {{
          t('toolbar.projectDirectory.pickerTruncated', {
            shown: level?.entries.length ?? 0,
            total: level?.total ?? 0
          })
        }}
      </p>

      <p
        v-if="state.error"
        class="m-0 break-all text-xs text-red-500 dark:text-red-400"
        data-test="dir-picker-bind-error">
        {{ state.error }}
      </p>

      <div class="flex justify-end gap-2">
        <Button
          :label="t('toolbar.projectDirectory.pickerCancel')"
          text
          severity="secondary"
          data-test="dir-picker-cancel"
          @click="visible = false" />
        <Button
          :label="t('toolbar.projectDirectory.pickerSelect')"
          icon="pi pi-check"
          :disabled="!canBind"
          data-test="dir-picker-select"
          @click="apply" />
      </div>
    </div>
  </Dialog>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import type { SystemDirEntry, SystemDirLevel } from '~/composables/bridge';

const props = defineProps<{
  sessionId: string;
  /** Where the dialog opens; '' starts at the server user's home. */
  initialPath?: string;
}>();
const visible = defineModel<boolean>('visible', { required: true });

const { t } = useI18n();
const store = useProjectDirectoryStore();

const level = ref<SystemDirLevel | null>(null);
const loading = ref(false);
const error = ref<string | null>(null);
const address = ref('');
const roots = ref<string[]>([]);
const binding = ref(false);
const typedAddress = ref(false);
const canBind = computed(
  () => !!address.value.trim() && (!!level.value || typedAddress.value) && !loading.value && !binding.value
);
let request = 0;
const state = computed(() => store.stateFor(props.sessionId));

/**
 * Load one level. A failed read keeps the dialog usable (up/retry still work)
 * and never binds anything.
 * @param path
 */
const load = async (path: string): Promise<void> => {
  const id = ++request;
  address.value = path;
  level.value = null;
  loading.value = true;
  error.value = null;
  try {
    const result = await fetchSystemDirs(path);
    if (id !== request) return;
    level.value = result;
    address.value = result.path;
    roots.value = result.roots ?? [];
  } catch (e) {
    if (id !== request) return;
    error.value = e instanceof Error ? e.message : t('toolbar.projectDirectory.pickerLoadFailed');
  } finally {
    if (id === request) loading.value = false;
  }
};

const enter = (entry: SystemDirEntry): void => {
  void load(entry.path);
};

const goUp = (): void => {
  const parent = level.value?.parent;
  if (parent) void load(parent);
};

/** Apply the folder the dialog is standing in (the server validates it). */
const apply = async (): Promise<void> => {
  const path = address.value.trim();
  if (!canBind.value) return;
  store.clearError(props.sessionId);
  binding.value = true;
  try {
    await store.select(props.sessionId, path);
    if (!store.stateFor(props.sessionId).error) visible.value = false;
  } finally {
    binding.value = false;
  }
};

// Reload on every open (and immediately when mounted open): the filesystem may
// have changed since the last look, and the initial path follows the (possibly
// parked) session binding.
watch(
  visible,
  isOpen => {
    if (!isOpen) {
      request++;
      return;
    }
    store.clearError(props.sessionId);
    typedAddress.value = false;
    void load(props.initialPath ?? '');
  },
  { immediate: true }
);
</script>
<style scoped>
.dir-address {
  min-width: 0;
  flex: 1;
  padding: 6px 8px;
  border: 1px solid var(--outline);
  border-radius: 6px;
  background: var(--surface);
  color: var(--ink);
}
</style>
