<template>
  <Dialog
    v-model:visible="visible"
    :header="t('assetLibrary.editVersion')"
    :modal="true"
    :style="{ width: '420px' }"
    data-test="skill-version-dialog">
    <div class="flex flex-col gap-3">
      <p class="m-0 text-xs text-gray-500 dark:text-gray-400">{{ skill?.name }}</p>
      <label class="flex flex-col gap-1 text-xs">
        {{ t('assetLibrary.newVersion') }}
        <input
          v-model="version"
          type="text"
          class="rounded border border-solid border-gray-light px-2 py-1 text-sm dark:border-[#555]"
          data-test="skill-version-input" />
      </label>
      <div
        class="max-h-32 overflow-y-auto text-xs"
        data-test="skill-version-history">
        <p
          v-for="(entry, index) in skill?.version_history ?? []"
          :key="`${entry.at}-${index}`"
          class="m-0 py-0.5">
          v{{ entry.version }} · {{ entry.action }} · {{ entry.source }} · {{ entry.at }}
        </p>
      </div>
      <p
        v-if="error"
        class="m-0 text-xs text-red-500"
        data-test="version-error">
        {{ error }}
      </p>
    </div>
    <template #footer>
      <div class="flex justify-end gap-2">
        <Button
          :label="t('assetLibrary.close')"
          severity="secondary"
          @click="visible = false" />
        <Button
          :label="t('assetLibrary.save')"
          icon="pi pi-check"
          :loading="saving"
          :disabled="!skill"
          data-test="version-submit"
          @click="submit" />
      </div>
    </template>
  </Dialog>
</template>

<script setup lang="ts">
import { ref, watch } from 'vue';
import { describeError } from '@/utils/describe-error';
import { useI18n } from 'vue-i18n';
import type { AssetSkillInfo } from '@/composables/bridge/asset-library';

const emit = defineEmits<{ updated: [name: string] }>();
const visible = defineModel<boolean>('visible', { required: true });
const props = defineProps<{ skill: AssetSkillInfo | null }>();
const { t } = useI18n();

const version = ref('');
const saving = ref(false);
const error = ref('');

watch(
  () => props.skill,
  skill => {
    version.value = skill?.version ?? '';
  },
  { immediate: true }
);

async function submit(): Promise<void> {
  if (!props.skill) return;
  saving.value = true;
  error.value = '';
  try {
    const result = await updateSkillVersion(props.skill.name, version.value.trim());
    if (!result?.success) throw new Error(result?.message || t('assetLibrary.invalid'));
    emit('updated', props.skill.name);
    visible.value = false;
  } catch (err) {
    error.value = describeError(err);
  } finally {
    saving.value = false;
  }
}
</script>
