<template>
  <Dialog
    v-model:visible="visible"
    :header="t('assetLibrary.addSessionToExperts')"
    :modal="true"
    :style="{ width: '460px' }"
    data-test="add-to-expert-dialog">
    <div class="flex flex-col gap-3">
      <label class="flex flex-col gap-1 text-xs">
        {{ t('assetLibrary.sourceName') }}
        <input
          v-model="name"
          type="text"
          class="rounded border border-solid border-gray-light px-2 py-1 text-sm dark:border-[#555]"
          data-test="add-expert-name" />
      </label>
      <label class="flex flex-col gap-1 text-xs">
        {{ t('assetLibrary.description') }}
        <input
          v-model="description"
          type="text"
          class="rounded border border-solid border-gray-light px-2 py-1 text-sm dark:border-[#555]"
          data-test="add-expert-description" />
      </label>
      <label class="flex flex-col gap-1 text-xs">
        {{ t('assetLibrary.role') }}
        <select
          v-model="role"
          class="rounded border border-solid border-gray-light px-2 py-1 text-sm dark:border-[#555]"
          data-test="add-expert-role">
          <option value="general">general</option>
          <option value="executor">executor</option>
          <option value="researcher">researcher</option>
          <option value="reviewer">reviewer</option>
          <option value="librarian">librarian</option>
        </select>
      </label>
      <pre
        class="m-0 max-h-28 overflow-auto rounded bg-gray-100 p-2 text-[11px] dark:bg-gray-800"
        data-test="add-expert-summary"
        >{{ summary }}</pre>
      <p
        v-if="error"
        class="m-0 text-xs text-red-500"
        data-test="add-expert-error">
        {{ error }}
      </p>
    </div>
    <template #footer>
      <div class="flex justify-end gap-2">
        <Button
          :label="t('assetLibrary.cancel')"
          severity="secondary"
          @click="visible = false" />
        <Button
          :label="t('assetLibrary.confirmAddToExperts')"
          icon="pi pi-check"
          :loading="saving"
          :disabled="!name.trim()"
          data-test="add-expert-submit"
          @click="submit" />
      </div>
    </template>
  </Dialog>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import type { ExpertSnapshot } from '@/composables/bridge/session';
import { emptyExpertConfig } from '@/stores/transports/expert-transport';
import { useExpertRegistryStore } from '@/stores/expert-registry';

const emit = defineEmits<{ created: [name: string] }>();
const visible = defineModel<boolean>('visible', { required: true });
const props = defineProps<{ sessionId: string; sessionTitle?: string }>();
const { t } = useI18n();
const expertStore = useExpertRegistryStore();

const snapshot = ref<ExpertSnapshot | null>(null);
const name = ref('');
const description = ref('');
const role = ref('general');
const saving = ref(false);
const error = ref('');

const summary = computed(() =>
  JSON.stringify(
    {
      model: snapshot.value?.model || '',
      thinking: snapshot.value?.thinking || '',
      skills: snapshot.value?.skills || [],
      persona_prompt: snapshot.value?.persona_prompt || ''
    },
    null,
    2
  )
);

watch(
  () => [visible.value, props.sessionId] as const,
  async ([isOpen, sessionId]) => {
    if (!isOpen || !sessionId) return;
    error.value = '';
    try {
      const response = await getExpertSnapshot(sessionId, props.sessionTitle);
      snapshot.value = response?.expert ?? null;
      name.value = snapshot.value?.name || props.sessionTitle || sessionId;
      description.value = snapshot.value?.description || '';
      role.value = snapshot.value?.functional_role || 'general';
    } catch (err) {
      error.value = err instanceof Error ? err.message : String(err);
    }
  },
  { immediate: true }
);

async function submit(): Promise<void> {
  saving.value = true;
  error.value = '';
  try {
    await expertStore.create({
      ...emptyExpertConfig(),
      name: name.value.trim(),
      description: description.value.trim(),
      persona_prompt: snapshot.value?.persona_prompt || t('assetLibrary.personaPlaceholder'),
      model: snapshot.value?.model || '',
      thinking: snapshot.value?.thinking || '',
      functional_role: role.value,
      skills: [...(snapshot.value?.skills || [])]
    });
    emit('created', name.value.trim());
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err);
  } finally {
    saving.value = false;
  }
}
</script>
