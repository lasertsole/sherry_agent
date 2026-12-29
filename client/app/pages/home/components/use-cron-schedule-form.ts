/**
 * Add/Edit cron form state and schedule translation for the right sidebar
 * (extracted from `CronPanel.vue` as part of F3). The typed translator adapter
 * `tr` is owned here (a schedule-display concern) rather than leaking into the
 * panel container. Schedule math comes from `~/utils/cron-schedule`.
 */
import { computed, ref, type Ref } from 'vue';
import type { CronJob, CronSchedule } from '@/composables/bridge';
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
import type { CronSavePayload } from './use-cron-jobs';

/** Local-scope translation function supplied by the owning panel. */
type Translate = (key: string, named?: Record<string, unknown>) => string;

const MIN_EVERY_MS = 1000;

/**
 * Create the cron add/edit form state, schedule translator and payload builder.
 * @param t
 * @param saving
 */
export function useCronScheduleForm(t: Translate, saving: Ref<boolean>) {
  /**
   * Typed translator adapter for the schedule helpers (named-argument calls only).
   * @param key
   * @param named
   */
  const tr: ScheduleTranslator = (key, named) => t(key, named);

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

  function everyToMs(): number | null {
    return everyValueToMs(form.value.everyValue, form.value.everyUnit);
  }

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

  /** Build the write payload from the current form. */
  function buildPayload(): CronSavePayload {
    return {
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
  }

  function formatTime(ms: number): string {
    return new Date(ms).toLocaleString();
  }

  function describeSchedule(job: CronJob): string {
    return describeScheduleText(job.schedule, tr, formatTime);
  }

  return {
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
  };
}
