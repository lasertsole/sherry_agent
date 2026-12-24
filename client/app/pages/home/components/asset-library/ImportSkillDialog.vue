<template>
  <Dialog
    v-model:visible="visible"
    :header="t('assetLibrary.importTitle')"
    :modal="true"
    :style="{ width: '460px' }"
    data-test="import-skill-dialog">
    <div class="flex flex-col gap-3">
      <p
        v-if="skills.length === 0"
        class="m-0 text-xs text-gray-500 dark:text-gray-400"
        data-test="import-empty">
        {{ t('assetLibrary.empty') }}
      </p>
      <label
        v-for="skill in skills"
        :key="skill.name"
        class="flex items-center gap-2 text-xs">
        <input
          v-model="selected"
          type="checkbox"
          :value="skill.name"
          :data-test="`import-skill-${skill.name}`" />
        <span class="truncate">{{ skill.name }}</span>
        <span class="ml-auto shrink-0 text-gray-500 dark:text-gray-400">v{{ skill.version }}</span>
      </label>
      <label class="flex flex-col gap-1 text-xs">
        {{ t('assetLibrary.targetExpert') }}
        <select
          v-model="expertId"
          class="rounded border border-solid border-gray-light px-2 py-1 text-sm dark:border-[#555]"
          data-test="import-target-expert">
          <option value="">{{ t('assetLibrary.mainAgent') }}</option>
          <option
            v-for="expert in expertStore.experts"
            :key="expert.name"
            :value="expert.name">
            {{ expert.name }}
          </option>
        </select>
      </label>
      <label class="flex flex-col gap-1 text-xs">
        {{ t('assetLibrary.targetCategory') }}
        <select
          v-model="category"
          class="rounded border border-solid border-gray-light px-2 py-1 text-sm dark:border-[#555]"
          data-test="import-target-category">
          <option value="auto">{{ t('assetLibrary.auto') }}</option>
          <option value="third_party">{{ t('assetLibrary.thirdParty') }}</option>
        </select>
      </label>
      <p
        v-if="error"
        class="m-0 text-xs text-red-500"
        data-test="import-error">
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
          :label="t('assetLibrary.import')"
          icon="pi pi-download"
          :loading="importing"
          :disabled="selected.length === 0"
          data-test="import-submit"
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
import { useExpertRegistryStore } from '@/stores/expert-registry';

const emit = defineEmits<{ imported: [names: string[]] }>();
const visible = defineModel<boolean>('visible', { required: true });
const props = withDefaults(
  defineProps<{
    initialCategory?: 'auto' | 'third_party';
    initialExpertId?: string;
  }>(),
  { initialCategory: 'auto', initialExpertId: '' }
);
const { t } = useI18n();
const expertStore = useExpertRegistryStore();

const skills = ref<AssetSkillInfo[]>([]);
const selected = ref<string[]>([]);
const expertId = ref('');
const category = ref<'auto' | 'third_party'>('auto');
const importing = ref(false);
const error = ref('');

watch(visible, async isOpen => {
  if (!isOpen) return;
  category.value = props.initialCategory;
  expertId.value = props.initialExpertId;
  void expertStore.loadAll();
  const response = await listAssetSkills();
  skills.value = response?.skills ?? [];
});

async function submit(): Promise<void> {
  importing.value = true;
  error.value = '';
  try {
    const result = await importFromAssetLibrary({
      names: selected.value,
      target_expert_id: expertId.value || null,
      target_category: category.value
    });
    if (!result?.success) throw new Error(result?.message || t('assetLibrary.invalid'));
    emit('imported', [...selected.value]);
    selected.value = [];
    visible.value = false;
  } catch (err) {
    error.value = describeError(err);
  } finally {
    importing.value = false;
  }
}
</script>
