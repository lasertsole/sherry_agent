<template>
  <div
    class="team-edit-panel p-4 overflow-y-auto h-full"
    data-test="team-edit-panel">
    <h3 class="font-medium mb-4">{{ isNew ? t('teams.create') : t('teams.edit') }}：{{ form.name || '...' }}</h3>

    <FormField
      :label="t('teams.name')"
      :hint="t('teams.nameHint')">
      <InputText
        v-model="form.name"
        :disabled="!isNew"
        class="w-full"
        data-test="team-form-name" />
    </FormField>
    <FormField :label="t('teams.description')">
      <InputText
        v-model="form.description"
        class="w-full"
        data-test="team-form-description" />
    </FormField>
    <FormField
      :label="t('teams.host')"
      :hint="t('teams.hostHint')">
      <InputText
        v-model="form.host"
        class="w-full"
        data-test="team-form-host" />
    </FormField>
    <FormField
      :label="t('teams.members')"
      :hint="t('teams.membersHint')">
      <MultiSelect
        v-model="form.members"
        :options="expertOptions"
        option-label="name"
        option-value="name"
        class="w-full"
        data-test="team-form-members" />
    </FormField>
    <FormField :label="t('teams.reusable')">
      <ToggleSwitch
        v-model="form.reusable"
        data-test="team-form-reusable" />
    </FormField>

    <div class="flex gap-2 mt-6">
      <Button
        :label="t('common.save')"
        icon="pi pi-check"
        data-test="team-save"
        :loading="saving"
        @click="onSave" />
      <Button
        v-if="!isNew"
        :label="t('common.delete')"
        icon="pi pi-trash"
        severity="danger"
        data-test="team-delete"
        @click="onDelete" />
      <Button
        :label="t('common.cancel')"
        text
        data-test="team-cancel"
        @click="onCancel" />
    </div>

    <div
      v-if="!isNew"
      class="mt-6 pt-4 border-t">
      <h4 class="font-medium mb-2">{{ t('teams.bindTitle') }}</h4>
      <p class="text-xs text-gray-500 dark:text-gray-400 mb-2">{{ t('teams.bindHint') }}</p>
      <div class="flex gap-2">
        <InputText
          v-model="bindSessionId"
          :placeholder="t('teams.sessionPlaceholder')"
          class="flex-1"
          data-test="team-bind-session" />
        <Button
          :label="t('teams.bind')"
          icon="pi pi-link"
          size="small"
          data-test="team-bind"
          :loading="binding"
          @click="onBind" />
      </div>
      <p
        v-if="bindResult"
        class="text-xs mt-2"
        :class="bindOk ? 'text-green-600' : 'text-red-500'"
        data-test="team-bind-result">
        {{ bindResult }}
      </p>
    </div>

    <p
      v-if="store.error"
      class="text-xs text-red-500 mt-2"
      data-test="team-error">
      {{ store.error }}
    </p>
  </div>
</template>

<script setup lang="ts">
import { logUtil } from '~/utils/log';
import { computed, onMounted, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { useTeamRegistryStore, type TeamConfig } from '@/stores/team-registry';
import { useExpertRegistryStore } from '@/stores/expert-registry';
import type { RightSidebarTabPayload } from '@/stores/right-sidebar';
import FormField from '@/components/FormField.vue';

const props = defineProps<{ payload?: RightSidebarTabPayload }>();
const emit = defineEmits<{ saved: [] }>();
const { t } = useI18n();
const store = useTeamRegistryStore();
const experts = useExpertRegistryStore();

const teamName = computed(() => props.payload?.teamName as string | null | undefined);
const isNew = computed(() => !teamName.value);
const form = ref<TeamConfig>(store.newConfig());
const saving = ref(false);
const binding = ref(false);
const bindSessionId = ref('');
const bindResult = ref('');
const bindOk = ref(false);

watch(
  teamName,
  name => {
    const found = name ? store.byName.get(name) : undefined;
    form.value = found ? { ...found, members: [...found.members] } : store.newConfig();
    bindResult.value = '';
  },
  { immediate: true }
);

const expertOptions = computed(() => experts.experts.map(expert => ({ name: expert.name })));

async function onSave(): Promise<void> {
  if (!form.value.name.trim()) return;
  saving.value = true;
  try {
    if (isNew.value) await store.create({ ...form.value });
    else await store.update(teamName.value!, { ...form.value });
    emit('saved');
  } finally {
    saving.value = false;
  }
}

const confirm = useConfirm();

/** Deletion is destructive: ask first, and only then hand off to the store. */
function onDelete(): void {
  if (isNew.value) return;
  const name = teamName.value!;
  confirm.require({
    header: t('common.confirmDelete'),
    message: t('teams.deleteConfirm', { name }),
    acceptProps: { label: t('common.delete'), severity: 'danger', icon: 'pi pi-trash' },
    rejectProps: { label: t('common.cancel'), severity: 'secondary' },
    accept: () => void doDelete(name)
  });
}

async function doDelete(name: string): Promise<void> {
  saving.value = true;
  try {
    await store.remove(name);
    emit('saved');
  } catch (e) {
    logUtil.e('[TeamEditPanel] delete failed:', name, e);
    // store.error renders the backend's reason in the panel; keep the tab open.
  } finally {
    saving.value = false;
  }
}

async function onBind(): Promise<void> {
  const sessionId = bindSessionId.value.trim();
  if (!sessionId || !teamName.value) return;
  binding.value = true;
  bindResult.value = '';
  try {
    // Demo mode never writes a binding; show the explicit demo hint instead of
    // the misleading "backend unreachable" failure text.
    if (store.useMock) {
      bindOk.value = false;
      bindResult.value = t('teams.bindDemo');
      return;
    }
    const ok = await store.bindSession(sessionId, teamName.value);
    bindOk.value = ok;
    bindResult.value = ok ? t('teams.bindSuccess') : t('teams.bindFail');
  } finally {
    binding.value = false;
  }
}

function onCancel(): void {
  emit('saved');
}

// Load the expert roster independently of ExpertListPanel: the team editor can
// be opened from a deep link without the experts nav ever being mounted.
onMounted(() => {
  if (experts.experts.length === 0) void experts.loadAll();
});
</script>
