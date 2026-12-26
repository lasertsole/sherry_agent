/**
 * Sherry config (sherry.jsonc) state machine for the settings panel (extracted
 * from `ConfigPanel.vue` as part of F1). Mirrors the env tab: snapshot taken
 * once on load; edits modify entry.value inside sherryEntries; on save the
 * changes are diffed against the snapshot and PUT to /sherry-config (backend
 * coerces types).
 *
 * The bridge helpers stay auto-imported so test mocks of
 * `@/composables/sherryConfig` continue to intercept reads/writes.
 */
import { computed, ref } from 'vue';
import type { SherryEntry } from '@/composables/sherryConfig';
import { logUtil } from '~/utils/log';

/** Local-scope translation function supplied by the owning panel. */
type Translate = (key: string, named?: Record<string, unknown>) => string;

/**
 * Human label/hint slugs for the sherry.jsonc keys the panel shows.
 *
 * Keyed by the dotted registry key; an UNKNOWN key (added by a later release)
 * still renders — its raw key becomes the label and it simply has no hint — so
 * the panel never hides a setting it does not know about yet.
 */
const SHERRY_ENTRY_SLUGS: Record<string, string> = {
  TOOL_CALL_TIMEOUT_MINUTES: 'toolCallTimeout',
  TOKEN_BUDGET_DEFAULT_CAP: 'tokenBudgetDefaultCap',
  TOKEN_BUDGET_USD_ENABLED: 'tokenBudgetUsdEnabled',
  LOG_LEVEL: 'logLevel',
  project_dir: 'projectDir',
  WORKSPACE_TEMPLATE_LANG: 'workspaceTemplateLang',
  'heartbeat.enabled': 'heartbeatEnabled',
  'curator.enabled': 'curatorEnabled',
  'curator.interval_hours': 'curatorIntervalHours',
  'curator.min_idle_hours': 'curatorMinIdleHours',
  'curator.stale_after_days': 'curatorStaleAfterDays',
  'curator.archive_after_days': 'curatorArchiveAfterDays',
  'curator.consolidate': 'curatorConsolidate',
  'curator.prune_builtins': 'curatorPruneBuiltins',
  'hooks.enabled': 'hooksEnabled',
  'browser.debug_capture': 'browserDebugCapture'
};

/**
 * Create the sherry.jsonc form state and its load/save/reset flow.
 * @param t Translation function from the panel's local i18n scope.
 * @returns The sherry config state and handlers.
 */
export function useConfigSherry(t: Translate) {
  const sherryEntries = ref<SherryEntry[]>([]);
  const originalSherryValues = ref<Record<string, string>>({});
  const sherryLoadError = ref('');
  const sherryLoaded = ref(false);

  const sherryHasChanges = computed(() =>
    sherryEntries.value.some(entry => entry.value !== originalSherryValues.value[entry.key])
  );

  /**
   * Localized label of one App Config entry.
   * @param key Dotted sherry.jsonc key.
   * @returns The localized label, or the raw key when unknown.
   */
  const sherryEntryLabel = (key: string): string => {
    const slug = SHERRY_ENTRY_SLUGS[key];
    return slug ? t(`config.sherry.entries.${slug}.label`) : key;
  };

  /**
   * Localized one-line explanation of one App Config entry ('' when unknown).
   * @param key Dotted sherry.jsonc key.
   * @returns The localized hint, or '' when unknown.
   */
  const sherryEntryHint = (key: string): string => {
    const slug = SHERRY_ENTRY_SLUGS[key];
    return slug ? t(`config.sherry.entries.${slug}.hint`) : '';
  };

  /** Whether every entry already shows its registry default (the reset is a no-op). */
  const sherryAtDefaults = computed(() =>
    sherryEntries.value.every(entry => entry.default === undefined || entry.value === entry.default)
  );

  /** Fill the form with the registry defaults; the footer's Save still writes them. */
  const resetSherryDefaults = (): void => {
    for (const entry of sherryEntries.value) {
      if (entry.default !== undefined) entry.value = entry.default;
    }
  };

  /** Lazily loads the sherry.jsonc config when the sherry tab is opened (backend GET /sherry-config) */
  const loadSherryConfig = async (): Promise<void> => {
    if (sherryLoaded.value) return;
    sherryLoaded.value = true;
    sherryLoadError.value = '';
    try {
      const payload = await readSherryConfig();
      sherryEntries.value = payload.entries || [];
      const snap: Record<string, string> = {};
      for (const e of sherryEntries.value) snap[e.key] = e.value;
      originalSherryValues.value = snap;
    } catch (e) {
      logUtil.e('[ConfigPanel] Failed to load sherry config:', e);
      sherryLoadError.value = t('config.sherry.loadError');
      sherryLoaded.value = false;
    }
  };

  /**
   * Writes sherry changes back to the backend (sherry.jsonc PUT).
   * @returns True on success (the caller keeps its own error surface).
   */
  const persistSherryChanges = async (): Promise<boolean> => {
    const changes: Record<string, string> = {};
    for (const e of sherryEntries.value) {
      if (e.value !== originalSherryValues.value[e.key]) changes[e.key] = e.value;
    }
    if (Object.keys(changes).length === 0) return true;
    const ok = await writeSherryConfig(changes);
    if (ok) {
      // Sync the snapshot to serve as the baseline for the next diff
      for (const e of sherryEntries.value) originalSherryValues.value[e.key] = e.value;
    }
    return ok;
  };

  /** Resets the sherry tab every time the dialog hides (cancel or save): reloads on next open */
  const resetSherryState = (): void => {
    sherryEntries.value = [];
    originalSherryValues.value = {};
    sherryLoadError.value = '';
    sherryLoaded.value = false;
  };

  return {
    sherryEntries,
    originalSherryValues,
    sherryLoadError,
    sherryHasChanges,
    sherryEntryLabel,
    sherryEntryHint,
    sherryAtDefaults,
    resetSherryDefaults,
    loadSherryConfig,
    persistSherryChanges,
    resetSherryState
  };
}
