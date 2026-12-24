<template>
  <Dialog
    v-model:visible="visible"
    :header="t('assetLibrary.newSessionFromExpert')"
    :modal="true"
    :style="{ width: '440px' }"
    data-test="new-session-from-expert-dialog">
    <div class="flex flex-col gap-3">
      <label class="flex flex-col gap-1 text-xs">
        {{ t('assetLibrary.selectExpert') }}
        <select
          v-model="expertName"
          class="rounded border border-solid border-gray-light px-2 py-1 text-sm dark:border-[#555]"
          data-test="new-session-expert-select">
          <option value="">{{ t('assetLibrary.close') }}</option>
          <option
            v-for="expert in expertStore.experts"
            :key="expert.name"
            :value="expert.name">
            {{ expert.name }}
          </option>
        </select>
      </label>
      <pre
        v-if="selected"
        class="m-0 max-h-28 overflow-auto rounded bg-gray-100 p-2 text-[11px] dark:bg-gray-800"
        data-test="new-session-expert-summary"
        >{{ summary }}</pre>
      <p
        v-if="error"
        class="m-0 text-xs text-red-500"
        data-test="new-session-expert-error">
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
          icon="pi pi-plus"
          :loading="creating"
          :disabled="!expertName"
          data-test="new-session-from-expert-submit"
          @click="submit" />
      </div>
    </template>
  </Dialog>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue';
import { describeError } from '@/utils/describe-error';
import { useI18n } from 'vue-i18n';
import { useExpertRegistryStore } from '@/stores/expert-registry';
import { ensureSessionCharacter } from '../session-character';

const emit = defineEmits<{ created: [sessionId: string] }>();
const visible = defineModel<boolean>('visible', { required: true });
const { t } = useI18n();
const expertStore = useExpertRegistryStore();
const router = useRouter();
const localePath = useLocalePath();

const expertName = ref('');
const creating = ref(false);
const error = ref('');

const selected = computed(() => expertStore.experts.find(e => e.name === expertName.value));
const summary = computed(() =>
  JSON.stringify(
    {
      model: selected.value?.model || '',
      thinking: selected.value?.thinking || '',
      role: selected.value?.functional_role || 'executor',
      skills: selected.value?.skills || []
    },
    null,
    2
  )
);

onMounted(() => {
  void expertStore.loadAll();
});

async function submit(): Promise<void> {
  if (!expertName.value) return;
  creating.value = true;
  error.value = '';
  try {
    const sessionId = crypto.randomUUID();
    const result = await createSessionFromExpert(expertName.value, sessionId, expertName.value);
    if (!result?.session_id) throw new Error(t('assetLibrary.invalid'));
    await ensureSessionCharacter(sessionId);
    const now = new Date();
    void cacheSessionMeta({
      id: sessionId,
      title: result.title || expertName.value,
      createTime: `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')} ${String(now.getHours()).padStart(2, '0')}:${String(now.getMinutes()).padStart(2, '0')}`,
      updatedAt: Date.now()
    }).catch(err => logUtil.e('[new-session-from-expert] meta cache failed:', err));
    emit('created', sessionId);
    visible.value = false;
    await router.push(localePath(`/home/${sessionId}`));
  } catch (err) {
    error.value = describeError(err);
  } finally {
    creating.value = false;
  }
}
</script>
