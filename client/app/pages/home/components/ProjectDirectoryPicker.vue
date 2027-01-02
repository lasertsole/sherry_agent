<template>
  <!-- In-app folder dialog for the browser build (the desktop build uses the OS
       picker instead). It takes ONE absolute path and nothing else: the dialog
       never enumerates the server's filesystem, so it cannot be used as a
       directory oracle. The server is the only authority on validity — it
       resolves the value and rejects anything that is not an existing
       directory when the bind is applied. -->
  <Dialog
    v-model:visible="visible"
    :header="t('toolbar.projectDirectory.pickerTitle')"
    :modal="true"
    class="w-[min(94vw,34rem)]">
    <div class="flex flex-col gap-3">
      <input
        v-model="address"
        class="dir-address"
        :aria-label="t('toolbar.projectDirectory.pickerAddress')"
        :placeholder="t('toolbar.projectDirectory.pickerAddress')"
        :disabled="binding"
        autocomplete="off"
        spellcheck="false"
        data-test="dir-picker-path"
        @keydown.enter.prevent="apply" />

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
          :loading="binding"
          data-test="dir-picker-select"
          @click="apply" />
      </div>
    </div>
  </Dialog>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';

const props = defineProps<{
  sessionId: string;
  /** The path the box opens with (the session's current binding). */
  initialPath?: string;
}>();
const visible = defineModel<boolean>('visible', { required: true });

const { t } = useI18n();
const store = useProjectDirectoryStore();

const address = ref('');
const binding = ref(false);
/** An empty box cannot be applied; the server judges everything else. */
const canBind = computed(() => !!address.value.trim() && !binding.value);
const state = computed(() => store.stateFor(props.sessionId));

/** Bind the typed absolute path (the server validates and normalises it). */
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

watch(
  visible,
  isOpen => {
    if (!isOpen) return;
    store.clearError(props.sessionId);
    address.value = props.initialPath ?? '';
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
