<template>
  <!-- Right-sidebar tab body: mounted and unmounted with its tab (the sidebar owns the
       tab label and the close button), so the mount drives the load. The add/edit
       form stays a dialog: it is an overlay, not part of the panel body. -->
  <div class="flex flex-col gap-3 h-full min-h-0 p-4 min-w-[280px]">
    <!-- Body scrolls on its own; the action row below stays pinned to the
         panel's bottom-right (the dialog it opens is unaffected). -->
    <div class="flex flex-1 min-h-0 flex-col gap-3 overflow-y-auto">
      <div
        v-if="loading"
        class="flex items-center justify-center py-8">
        <ProgressSpinner style="width: 2rem; height: 2rem" />
      </div>
      <template v-else>
        <!-- Empty state -->
        <div
          v-if="!jobs.length"
          class="text-sm text-gray-400 dark:text-gray-500 pb-1">
          {{ t('config.cron.empty') }}
        </div>

        <!-- Job list -->
        <div class="flex flex-col gap-2">
          <div
            v-for="job in jobs"
            :key="job.id"
            class="flex flex-col gap-1 border border-gray-200 dark:border-gray-700 rounded-lg px-3 py-2">
            <div class="flex items-center justify-between gap-2">
              <div class="flex items-center gap-2 min-w-0">
                <ToggleSwitch
                  :modelValue="job.enabled"
                  :disabled="busyToggleIds.has(job.id)"
                  @change="toggleJob(job)" />
                <span class="font-semibold text-sm truncate">{{ job.name }}</span>
              </div>
              <div class="flex items-center gap-1 shrink-0">
                <Button
                  :label="t('config.cron.run')"
                  icon="pi pi-play"
                  size="small"
                  severity="success"
                  text
                  v-debounce:click.500="() => runJob(job)" />
                <Button
                  :label="t('config.cron.edit')"
                  icon="pi pi-pencil"
                  size="small"
                  severity="secondary"
                  text
                  @click="openEditJob(job)" />
                <Button
                  :label="t('config.cron.delete')"
                  icon="pi pi-trash"
                  size="small"
                  severity="danger"
                  text
                  v-debounce:click.500="() => removeJob(job)" />
              </div>
            </div>
            <div class="flex flex-col gap-0.5 text-xs text-gray-500 dark:text-gray-400">
              <div class="font-mono">{{ describeSchedule(job) }}</div>
              <div class="truncate">{{ job.payload.message }}</div>
              <div
                v-if="job.payload.skills?.length"
                class="flex flex-wrap gap-1">
                <span
                  v-for="skillName in job.payload.skills"
                  :key="skillName"
                  class="px-1.5 py-0.5 rounded bg-sky-100 dark:bg-sky-900/30 text-sky-600 dark:text-sky-300">
                  {{ skillName }}
                </span>
              </div>
              <div
                v-if="job.state?.nextRunAtMs"
                class="text-gray-400 dark:text-gray-500">
                {{ t('config.cron.nextRun') }}: {{ formatTime(job.state.nextRunAtMs) }}
              </div>
              <div
                v-if="job.state?.lastStatus"
                class="text-gray-400 dark:text-gray-500">
                {{ t('config.cron.lastStatus') }}: {{ job.state.lastStatus }}
                <span
                  v-if="job.state.lastError"
                  class="ml-1 text-red-500 dark:text-red-400"
                  >{{ job.state.lastError }}</span
                >
              </div>
            </div>
          </div>
        </div>
      </template>
    </div>

    <!-- Action row: pinned to the panel's bottom-right. -->
    <div class="shrink-0 flex justify-end">
      <Button
        :label="t('config.cron.addJob')"
        icon="pi pi-plus"
        severity="secondary"
        outlined
        size="small"
        @click="openNewJob" />
    </div>

    <!-- Add/Edit job dialog -->
    <Dialog
      v-model:visible="editing"
      :header="editingId ? t('config.cron.editTitle') : t('config.cron.addTitle')"
      :modal="true"
      :closable="true"
      class="w-[95vw] md:w-[640px]">
      <div class="flex flex-col gap-3">
        <div class="flex flex-col gap-1">
          <label class="text-sm">{{ t('config.cron.name') }}</label>
          <InputText
            v-model="form.name"
            class="w-full"
            :placeholder="t('config.cron.namePlaceholder')" />
        </div>

        <div class="flex flex-col gap-1">
          <label class="text-sm">{{ t('config.cron.scheduleType') }}</label>
          <div class="flex gap-2">
            <SelectButton
              v-model="form.scheduleType"
              :options="scheduleTypeOptions"
              optionLabel="label"
              optionValue="value"
              class="w-full" />
          </div>
        </div>

        <!-- Schedule-specific fields -->
        <div
          v-if="form.scheduleType === 'at'"
          class="flex flex-col gap-1">
          <label class="text-sm">{{ t('config.cron.atTime') }}</label>
          <Calendar
            v-model="form.atDate"
            showTime
            hourFormat="24"
            fluid
            class="w-full" />
        </div>

        <div
          v-else-if="form.scheduleType === 'every'"
          class="flex flex-col gap-1">
          <label class="text-sm">{{ t('config.cron.everyInterval') }}</label>
          <div class="flex items-center gap-2">
            <InputNumber
              v-model="form.everyValue"
              :min="1"
              class="w-32"
              :placeholder="t('config.cron.intervalValue')" />
            <Select
              v-model="form.everyUnit"
              :options="everyUnitOptions"
              optionLabel="label"
              optionValue="value"
              class="w-40" />
          </div>
          <small
            v-if="everyBelowFloor"
            class="text-red-500 dark:text-red-400">
            {{ t('config.cron.intervalTooSmall') }}
          </small>
        </div>

        <div
          v-else
          class="flex flex-col gap-1">
          <label class="text-sm">{{ t('config.cron.cronExpr') }}</label>
          <InputText
            v-model="form.expr"
            class="w-full font-mono"
            placeholder="*/5 * * * *" />
        </div>

        <div class="flex flex-col gap-1">
          <label class="text-sm">{{ t('config.cron.message') }}</label>
          <Textarea
            v-model="form.message"
            class="w-full font-mono text-sm"
            rows="3"
            autoResize
            :placeholder="t('config.cron.messagePlaceholder')" />
        </div>

        <!-- Skill binding (optional): selected skills are pre-loaded before the
             prompt runs — the cron sets when, the skill sets how. -->
        <div class="flex flex-col gap-1">
          <label class="text-sm">{{ t('config.cron.skills') }}</label>
          <div
            v-if="!availableSkills.length"
            class="text-xs text-gray-400 dark:text-gray-500">
            {{ t('config.cron.skillsEmpty') }}
          </div>
          <div
            v-else
            class="flex flex-wrap gap-x-4 gap-y-2 max-h-40 overflow-y-auto border border-gray-200 dark:border-gray-700 rounded-lg p-2">
            <div
              v-for="skill in availableSkills"
              :key="skill.name"
              class="flex items-center gap-1.5">
              <Checkbox
                v-model="form.skills"
                :value="skill.name"
                :inputId="`cron-skill-${skill.name}`" />
              <label
                :for="`cron-skill-${skill.name}`"
                class="text-xs cursor-pointer select-none">
                {{ skill.name }}
              </label>
            </div>
          </div>
          <small class="text-xs text-gray-400 dark:text-gray-500">
            {{ t('config.cron.skillsHint') }}
          </small>
        </div>

        <div class="flex items-center gap-2">
          <Checkbox
            v-model="form.deliver"
            :binary="true"
            inputId="cron-deliver" />
          <label
            for="cron-deliver"
            class="text-sm"
            >{{ t('config.cron.deliver') }}</label
          >
        </div>

        <template v-if="form.deliver">
          <div class="flex flex-col gap-1">
            <label class="text-sm">{{ t('config.cron.channel') }}</label>
            <InputText
              v-model="form.channel"
              class="w-full"
              :placeholder="t('config.cron.channelPlaceholder')" />
          </div>
          <div class="flex flex-col gap-1">
            <label class="text-sm">{{ t('config.cron.to') }}</label>
            <InputText
              v-model="form.to"
              class="w-full"
              :placeholder="t('config.cron.toPlaceholder')" />
          </div>
        </template>

        <div class="flex items-center gap-2">
          <Checkbox
            v-model="form.deleteAfterRun"
            :binary="true"
            inputId="cron-delete-after-run" />
          <label
            for="cron-delete-after-run"
            class="text-sm"
            >{{ t('config.cron.deleteAfterRun') }}</label
          >
        </div>
      </div>

      <template #footer>
        <div class="flex gap-2 justify-end">
          <Button
            :label="t('config.cancel')"
            icon="pi pi-times"
            severity="secondary"
            @click="cancelEdit" />
          <Button
            :label="t('config.save')"
            icon="pi pi-check"
            :loading="saving"
            :disabled="!canSaveEdit"
            v-debounce:click.500="handleSaveJob" />
        </div>
      </template>
    </Dialog>
  </div>
</template>

<script lang="ts" setup>
import { onMounted } from 'vue';
import { useI18n } from 'vue-i18n';
import messages from '@/i18n/locales/components/CronPanel.json';
import { useCronJobs } from './use-cron-jobs';
import { useCronScheduleForm } from './use-cron-schedule-form';

const { t } = useI18n({ useScope: 'local', messages });

const {
  loading,
  saving,
  jobs,
  availableSkills,
  busyToggleIds,
  loadJobs,
  loadSkills,
  toggleJob,
  runJob,
  removeJob,
  saveJob
} = useCronJobs();

const {
  editing,
  editingId,
  form,
  scheduleTypeOptions,
  everyUnitOptions,
  canSaveEdit,
  everyBelowFloor,
  openNewJob,
  openEditJob,
  cancelEdit,
  buildPayload,
  formatTime,
  describeSchedule
} = useCronScheduleForm(t, saving);

async function handleSaveJob() {
  if (!canSaveEdit.value) return;
  if (await saveJob(buildPayload(), editingId.value)) cancelEdit();
}

// The tab's lifetime drives the load.
onMounted(() => {
  loadJobs();
  loadSkills();
});
</script>
