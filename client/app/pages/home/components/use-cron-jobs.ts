/**
 * Cron job list, enable/run/delete actions and skill catalogue for the right
 * sidebar (extracted from `CronPanel.vue` as part of F3). Bridge helpers stay
 * auto-imported so test mocks of `~/composables/bridge` continue to intercept
 * reads/writes.
 */
import { ref } from 'vue';
import type { CronJob, SkillInfo } from '@/composables/bridge';
import { logUtil } from '~/utils/log';

export interface CronSavePayload {
  name: string;
  message: string;
  schedule: CronJob['schedule'];
  deliver: boolean;
  channel: string | null;
  to: string | null;
  delete_after_run: boolean;
  skills: string[] | null;
}

/** Create the job list state and its load/toggle/run/remove/save actions. */
export function useCronJobs() {
  const loading = ref(false);
  const saving = ref(false);
  const jobs = ref<CronJob[]>([]);
  /** Skills offered by the binding picker (loaded once on mount). */
  const availableSkills = ref<SkillInfo[]>([]);
  /** Ids with an enable/disable toggle in flight (change event bypasses the debounce directive). */
  const busyToggleIds = ref<Set<string>>(new Set());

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

  /**
   * Persist a create/update payload; returns true on success (caller closes the dialog).
   * @param payload
   * @param editingId
   */
  async function saveJob(payload: CronSavePayload, editingId: string | null): Promise<boolean> {
    saving.value = true;
    try {
      if (editingId) {
        await updateCronJob(editingId, payload);
      } else {
        await addCronJob(payload);
      }
      await loadJobs();
      return true;
    } catch (e) {
      logUtil.e('[CronPanel] Failed to save job:', e);
      return false;
    } finally {
      saving.value = false;
    }
  }

  return {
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
  };
}
