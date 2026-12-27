<template>
  <Dialog
    v-model:visible="visible"
    :header="t('assetLibrary.createSkillTitle')"
    :modal="true"
    :style="{ width: '460px' }"
    data-test="scaffold-skill-dialog">
    <div class="flex flex-col gap-3">
      <label class="flex flex-col gap-1 text-xs">
        {{ t('assetLibrary.description') }}
        <textarea
          v-model="description"
          autofocus
          rows="3"
          class="rounded border border-solid border-gray-light px-2 py-1 text-sm dark:border-[#555]"
          data-test="scaffold-description" />
      </label>
      <label class="flex flex-col gap-1 text-xs">
        {{ t('assetLibrary.name') }}
        <input
          v-model="name"
          type="text"
          class="rounded border border-solid border-gray-light px-2 py-1 text-sm dark:border-[#555]"
          data-test="scaffold-name" />
      </label>
      <label class="flex flex-col gap-1 text-xs">
        {{ t('assetLibrary.expert') }}
        <select
          v-model="expertId"
          class="rounded border border-solid border-gray-light px-2 py-1 text-sm dark:border-[#555]"
          data-test="scaffold-expert">
          <option value="">{{ t('assetLibrary.mainAgent') }}</option>
          <option
            v-for="expert in expertStore.experts"
            :key="expert.name"
            :value="expert.name">
            {{ expert.name }}
          </option>
        </select>
      </label>
      <p
        v-if="error"
        class="m-0 text-xs text-red-500"
        data-test="scaffold-error">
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
          :label="t('assetLibrary.create')"
          icon="pi pi-check"
          :loading="creating"
          :disabled="!description.trim()"
          data-test="scaffold-submit"
          @click="submit" />
      </div>
    </template>
  </Dialog>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue';
import { describeError } from '@/utils/describe-error';
import { useI18n } from 'vue-i18n';
import { useExpertRegistryStore } from '@/stores/expert-registry';

const emit = defineEmits<{ created: [name: string] }>();
const visible = defineModel<boolean>('visible', { required: true });
const { t } = useI18n();
const expertStore = useExpertRegistryStore();

const description = ref('');
const name = ref('');
const expertId = ref('');
const creating = ref(false);
const error = ref('');

onMounted(() => {
  void expertStore.loadAll();
});

async function submit(): Promise<void> {
  creating.value = true;
  error.value = '';
  try {
    const result = await scaffoldSkill(
      description.value.trim(),
      name.value.trim() || undefined,
      expertId.value || undefined
    );
    if (!result?.name) throw new Error('empty scaffold response');
    emit('created', result.name);
    description.value = '';
    name.value = '';
    visible.value = false;
  } catch (err) {
    error.value = describeError(err);
  } finally {
    creating.value = false;
  }
}
</script>
