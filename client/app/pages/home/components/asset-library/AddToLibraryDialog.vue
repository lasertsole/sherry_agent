<template>
  <Dialog
    v-model:visible="visible"
    :header="t('assetLibrary.addTitle')"
    :modal="true"
    :style="{ width: '420px' }"
    data-test="add-to-library-dialog">
    <div class="flex flex-col gap-3">
      <label class="flex flex-col gap-1 text-xs">
        {{ t('assetLibrary.expert') }}
        <select
          v-model="expertId"
          class="rounded border border-solid border-gray-light px-2 py-1 text-sm dark:border-[#555]"
          data-test="add-source-expert">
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
        {{ t('assetLibrary.category') }}
        <select
          v-model="category"
          class="rounded border border-solid border-gray-light px-2 py-1 text-sm dark:border-[#555]"
          data-test="add-source-category">
          <option value="auto">{{ t('assetLibrary.auto') }}</option>
          <option value="third_party">{{ t('assetLibrary.thirdParty') }}</option>
        </select>
      </label>
      <label class="flex flex-col gap-1 text-xs">
        {{ t('assetLibrary.sourceName') }}
        <input
          v-model="skillName"
          type="text"
          class="rounded border border-solid border-gray-light px-2 py-1 text-sm dark:border-[#555]"
          data-test="add-source-name" />
      </label>
      <p
        v-if="error"
        class="m-0 text-xs text-red-500"
        data-test="add-error">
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
          :label="t('assetLibrary.addToLibrary')"
          icon="pi pi-check"
          :loading="sending"
          :disabled="!skillName.trim()"
          data-test="add-submit"
          @click="submit" />
      </div>
    </template>
  </Dialog>
</template>

<script setup lang="ts">
import { onMounted, ref, watch } from 'vue';
import { describeError } from '@/utils/describe-error';
import { useI18n } from 'vue-i18n';
import { useExpertRegistryStore } from '@/stores/expert-registry';

const emit = defineEmits<{ added: [name: string] }>();
const visible = defineModel<boolean>('visible', { required: true });
const props = withDefaults(
  defineProps<{
    initialName?: string;
    initialCategory?: 'auto' | 'third_party';
    initialSourceExpertId?: string;
  }>(),
  { initialName: '', initialCategory: 'auto', initialSourceExpertId: '' }
);
const { t } = useI18n();
const expertStore = useExpertRegistryStore();

const expertId = ref('');
const category = ref<'auto' | 'third_party'>('auto');
const skillName = ref('');
const sending = ref(false);
const error = ref('');

onMounted(() => {
  void expertStore.loadAll();
});

watch(visible, isOpen => {
  if (!isOpen) return;
  skillName.value = props.initialName;
  category.value = props.initialCategory;
  expertId.value = props.initialSourceExpertId;
});

async function submit(): Promise<void> {
  sending.value = true;
  error.value = '';
  try {
    const result = await sendToAssetLibrary({
      name: skillName.value.trim(),
      source_type: category.value,
      source_expert_id: expertId.value || null
    });
    if (!result?.success) throw new Error(result?.message || t('assetLibrary.invalid'));
    emit('added', skillName.value.trim());
    skillName.value = '';
    visible.value = false;
  } catch (err) {
    error.value = describeError(err);
  } finally {
    sending.value = false;
  }
}
</script>
