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
import { ref, computed, onMounted } from 'vue';
import { useI18n } from 'vue-i18n';
import messages from '@/i18n/locales/components/CronPanel.json';
import type { CronJob, CronSchedule, SkillInfo } from '@/composables/bridge';
import { logUtil } from '~/utils/log';
import {
  DAY_MS,
  HOUR_MS,
  MINUTE_MS,
  SECOND_MS,
  buildSchedule as buildScheduleFromForm,
  describeSchedule as describeScheduleText,
  everyValueToMs,
  type ScheduleTranslator
} from '~/utils/cron-schedule';

const { t } = useI18n({ useScope: 'local', messages });

/**
 * Typed translator adapter for the schedule helpers (named-argument calls only).
 * @param key
 * @param named
 */
const tr: ScheduleTranslator = (key, named) => t(key, named);

const loading = ref(false);
const saving = ref(false);
const jobs = ref<CronJob[]>([]);
/** Skills offered by the binding picker (loaded once on mount). */
const availableSkills = ref<SkillInfo[]>([]);
/** Set of task ids with an enable/disable toggle in flight (the change event bypasses the debounce directive, so this in-flight guard prevents rapid double clicks) */
const busyToggleIds = ref<Set<string>>(new Set());

// ── Add / Edit form state ─────────────────────────
const editing = ref(false);
const editingId = ref<string | null>(null);

const scheduleTypeOptions = computed(() => [
  { label: t('config.cron.typeAt'), value: 'at' },
  { label: t('config.cron.typeEvery'), value: 'every' },
  { label: t('config.cron.typeCron'), value: 'cron' }
]);

const everyUnitOptions = computed(() => [
  { label: t('config.cron.unitSeconds'), value: 's' },
  { label: t('config.cron.unitMinutes'), value: 'm' },
  { label: t('config.cron.unitHours'), value: 'h' },
  { label: t('config.cron.unitDays'), value: 'd' }
]);

const MIN_EVERY_MS = 1000;

const form = ref({
  name: '',
  scheduleType: 'every' as 'at' | 'every' | 'cron',
  atDate: new Date() as Date | null,
  everyValue: 5 as number | null,
  everyUnit: 'm' as string,
  expr: '' as string,
  message: '',
  skills: [] as string[],
  deliver: false,
  channel: '' as string | null,
  to: '' as string | null,
  deleteAfterRun: false
});

const canSaveEdit = computed(() => {
  if (saving.value) return false;
  if (!form.value.name.trim()) return false;
  if (!form.value.message.trim()) return false;
  if (form.value.scheduleType === 'at' && !form.value.atDate) return false;
  if (form.value.scheduleType === 'every') {
    const ms = everyToMs();
    if (!ms || ms < MIN_EVERY_MS) return false;
  }
  if (form.value.scheduleType === 'cron' && !form.value.expr.trim()) return false;
  return true;
});

const everyBelowFloor = computed(() => {
  if (form.value.scheduleType !== 'every') return false;
  const ms = everyToMs();
  return ms !== null && ms < MIN_EVERY_MS;
});

function everyToMs(): number | null {
  return everyValueToMs(form.value.everyValue, form.value.everyUnit);
}

function buildSchedule(): CronSchedule {
  return buildScheduleFromForm({
    scheduleType: form.value.scheduleType,
    atDate: form.value.atDate,
    everyValue: form.value.everyValue,
    everyUnit: form.value.everyUnit,
    expr: form.value.expr
  });
}

function resetForm() {
  form.value = {
    name: '',
    scheduleType: 'every',
    atDate: new Date(),
    everyValue: 5,
    everyUnit: 'm',
    expr: '',
    message: '',
    skills: [],
    deliver: false,
    channel: null,
    to: null,
    deleteAfterRun: false
  };
}

function openNewJob() {
  resetForm();
  editingId.value = null;
  editing.value = true;
}

function openEditJob(job: CronJob) {
  editingId.value = job.id;
  const s = job.schedule;
  // Reconstruct schedule-type specific fields from the stored schedule.
  let scheduleType: 'at' | 'every' | 'cron' = 'cron';
  if (s.kind === 'at') scheduleType = 'at';
  else if (s.kind === 'every') scheduleType = 'every';

  let atDate: Date | null = null;
  if (s.atMs) atDate = new Date(s.atMs);

  let everyValue: number | null = 5;
  let everyUnit = 'm';
  if (s.everyMs) {
    // Choose the largest whole unit that evenly divides the interval.
    if (s.everyMs % DAY_MS === 0) {
      everyValue = s.everyMs / DAY_MS;
      everyUnit = 'd';
    } else if (s.everyMs % HOUR_MS === 0) {
      everyValue = s.everyMs / HOUR_MS;
      everyUnit = 'h';
    } else if (s.everyMs % MINUTE_MS === 0) {
      everyValue = s.everyMs / MINUTE_MS;
      everyUnit = 'm';
    } else {
      everyValue = s.everyMs / SECOND_MS;
      everyUnit = 's';
    }
  }

  form.value = {
    name: job.name,
    scheduleType,
    atDate,
    everyValue,
    everyUnit,
    expr: s.expr ?? '',
    message: job.payload.message,
    skills: job.payload.skills ?? [],
    deliver: job.payload.deliver,
    channel: job.payload.channel ?? null,
    to: job.payload.to ?? null,
    deleteAfterRun: job.deleteAfterRun
  };
  editing.value = true;
}

function cancelEdit() {
  editing.value = false;
  editingId.value = null;
}

async function handleSaveJob() {
  if (!canSaveEdit.value) return;
  saving.value = true;
  try {
    const payload = {
      name: form.value.name.trim(),
      message: form.value.message.trim(),
      schedule: buildSchedule(),
      deliver: form.value.deliver,
      channel: form.value.deliver ? form.value.channel : null,
      to: form.value.deliver ? form.value.to : null,
      delete_after_run: form.value.deleteAfterRun,
      // Empty selection clears the binding (null, not []).
      skills: form.value.skills.length > 0 ? form.value.skills : null
    };
    if (editingId.value) {
      await updateCronJob(editingId.value, payload);
    } else {
      await addCronJob(payload);
    }
    editing.value = false;
    editingId.value = null;
    await loadJobs();
  } catch (e) {
    logUtil.e('[CronPanel] Failed to save job:', e);
  } finally {
    saving.value = false;
  }
}

// ── Job list actions ──────────────────────────────
async function toggleJob(job: CronJob) {
  if (busyToggleIds.value.has(job.id)) return;
  busyToggleIds.value = new Set(busyToggleIds.value).add(job.id);
  try {
    await enableCronJob(job.id, !job.enabled);
    await loadJobs();
  } catch (e) {
    logUtil.e('[CronPanel] Failed to toggle job:', e);
  } finally {
    busyToggleIds.value = new Set(busyToggleIds.value);
    busyToggleIds.value.delete(job.id);
  }
}

async function runJob(job: CronJob) {
  try {
    await runCronJob(job.id, true);
    await loadJobs();
  } catch (e) {
    logUtil.e('[CronPanel] Failed to run job:', e);
  }
}

async function removeJob(job: CronJob) {
  try {
    await deleteCronJob(job.id);
    await loadJobs();
  } catch (e) {
    logUtil.e('[CronPanel] Failed to delete job:', e);
  }
}

// ── Display helpers ───────────────────────────────
function describeSchedule(job: CronJob): string {
  return describeScheduleText(job.schedule, tr, formatTime);
}

function formatTime(ms: number): string {
  return new Date(ms).toLocaleString();
}

async function loadJobs() {
  loading.value = true;
  try {
    const data = await listCronJobs(true);
    jobs.value = data.jobs ?? [];
  } catch (e) {
    logUtil.e('[CronPanel] Failed to load jobs:', e);
    jobs.value = [];
  } finally {
    loading.value = false;
  }
}

/** Load the picker's skill list; a failure leaves the picker empty, never blocks the panel. */
async function loadSkills() {
  try {
    const data = await listSkills();
    availableSkills.value = data.skills ?? [];
  } catch (e) {
    logUtil.e('[CronPanel] Failed to load skills:', e);
    availableSkills.value = [];
  }
}

// The tab's lifetime drives the load.
onMounted(() => {
  loadJobs();
  loadSkills();
});
</script>
