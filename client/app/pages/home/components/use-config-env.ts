/**
 * Three-file env config state machine for the settings panel (extracted from
 * `ConfigPanel.vue` as part of F1). The Model Config tab shows THREE sources
 * merged — the model families from .models, the browser / tracing groups from
 * .network, and what remains in .env (sandbox / gateway / login) — and every
 * group carries its `source`, so a save writes each group back through ITS OWN
 * endpoint. Snapshot taken once on load; edits modify entry.value in place, and
 * on save the changes are diffed against the snapshot.
 *
 * The bridge helpers stay auto-imported so test mocks of
 * `@/composables/env` and `@/composables/model-config` continue to intercept
 * reads/writes.
 */
import { computed, ref } from 'vue';
import type { ConfigSource, EnvGroup, ModelRoleEffective, SourcedEnvGroup } from '@/composables/env';
import { MAX_TOKEN_GUARD_KEYS, MIN_REQUIRED_MAX_TOKEN } from '@/constants/env';
import { logUtil } from '~/utils/log';

/** Local-scope translation function supplied by the owning panel. */
type Translate = (key: string, named?: Record<string, unknown>) => string;

/** Localized headings for the two optional internal model families. */
const GROUP_TITLE_KEYS: Record<string, string> = {
  TASKFLOW_LLM: 'config.llm.groupTaskflow',
  COMPRESSION_LLM: 'config.llm.groupCompression',
  SUBAGENT_LLM: 'config.llm.groupSubagent'
};

/**
 * Local-model prefetch family behind a group's built-in local entry. The two
 * internal families reuse the auxiliary GGUF and the per-role families reuse
 * the MAIN model's weights (no second download), so their download box reports
 * the family they actually load.
 */
const LOCAL_DOWNLOAD_GROUP: Record<string, string> = {
  TASKFLOW_LLM: 'AUXILIARY_LLM',
  COMPRESSION_LLM: 'AUXILIARY_LLM',
  SUBAGENT_LLM: 'MAIN_LLM'
};

// LANGSMITH + SHERRY_BROWSER (from .network) and the catch-all `other` (from
// .env) are application settings, not model settings: the App Config tab
// renders them, while the Model Config tab keeps only the model/network groups.
const MOVED_TO_APP_CONFIG = new Set(['LANGSMITH', 'SHERRY_BROWSER', 'other']);

/**
 * Create the .models / .network / .env form state and its load/save/reset flow.
 * @param t Translation function from the panel's local i18n scope.
 * @returns The env config state, derived views and handlers.
 */
export function useConfigEnv(t: Translate) {
  const envGroups = ref<SourcedEnvGroup[]>([]);
  const originalEnvValues = ref<Record<string, string>>({});
  const envLoadError = ref('');

  /** Per-family effective judge/role model rows (the "inherits from" labels). */
  const roleEffective = ref<Record<string, ModelRoleEffective>>({});

  /** Whether the env config has already been loaded (avoids duplicate GETs) */
  const envLoaded = ref(false);

  /**
   * Localized group heading, falling back to the raw group name.
   * @param name
   */
  const groupTitle = (name: string): string => (GROUP_TITLE_KEYS[name] ? t(GROUP_TITLE_KEYS[name]!) : name);

  /**
   * Local model prefetch family for a group's built-in local entry.
   * @param name
   */
  const downloadGroupFor = (name: string): string => LOCAL_DOWNLOAD_GROUP[name] ?? name;

  /** Refresh the effective-model map after a load or a successful write.
   *
   * Decoration only: a failed read (or a transport mock that lacks it) leaves
   * the previous map in place instead of surfacing an unhandled rejection.
   */
  const refreshModelRoles = async (): Promise<void> => {
    try {
      const rows = await readModelRoles();
      const next: Record<string, ModelRoleEffective> = {};
      for (const row of rows) next[row.family] = row;
      roleEffective.value = next;
    } catch {
      /* keep the last known effective map */
    }
  };

  /** Computes whether the env config has changes (used for canSave and save decisions) */
  const envHasChanges = computed(() =>
    envGroups.value.some(group => group.entries.some(entry => entry.value !== originalEnvValues.value[entry.key]))
  );

  const modelTabGroups = computed(() => envGroups.value.filter(group => !MOVED_TO_APP_CONFIG.has(group.name)));
  const appConfigGroups = computed(() => envGroups.value.filter(group => MOVED_TO_APP_CONFIG.has(group.name)));
  const groupHasChanges = (group: SourcedEnvGroup): boolean =>
    group.entries.some(entry => entry.value !== originalEnvValues.value[entry.key]);

  // ── MAIN_LLM model profiles (the panel owns its own profile list) ──────────
  const llmProfiles = useLlmProfilesStore();

  /** Live config values per group (seed + active-inference input for the panels). */
  const groupValues = computed<Record<string, Record<string, string>>>(() => {
    const all: Record<string, Record<string, string>> = {};
    for (const group of envGroups.value) {
      const values: Record<string, string> = {};
      for (const entry of group.entries) values[entry.key] = entry.value;
      all[group.name] = values;
    }
    return all;
  });

  /** Secret key → whether the backend stores a value (the value itself never arrives). */
  const configuredSecrets = computed<Record<string, Record<string, boolean>>>(() => {
    const all: Record<string, Record<string, boolean>> = {};
    for (const group of envGroups.value) {
      const flags: Record<string, boolean> = {};
      for (const entry of group.entries) {
        if (entry.secret) flags[entry.key] = entry.configured === true;
      }
      all[group.name] = flags;
    }
    return all;
  });

  /**
   * Apply a model profile: write its MAIN_LLM_* parameters into .models through
   * the env tab's write path, then sync the tab's draft/snapshot so the diff stays
   * clean. The green dot follows only a SUCCESSFUL write.
   * @param groupName
   * @param payload
   * @param payload.id
   * @param payload.params
   */
  const applyModelProfile = async (groupName: string, payload: { id: string; params: Record<string, string> }) => {
    // An empty secret means "keep the stored credential"; it must never be
    // written as an empty string. Non-empty typed keys are sent normally.
    const params: Record<string, string> = {};
    for (const [key, value] of Object.entries(payload.params)) {
      if (key.endsWith('_API_KEY') && !String(value ?? '').trim()) continue;
      params[key] = value;
    }
    const ok = await writeModelsConfig(params);
    if (!ok) {
      envLoadError.value = t('config.env.saveFailed');
      return;
    }
    envLoadError.value = '';
    const group = envGroups.value.find(g => g.name === groupName);
    for (const entry of group?.entries ?? []) {
      if (!(entry.key in params)) continue;
      if (entry.secret) {
        entry.value = '';
        entry.configured = true;
      } else {
        entry.value = params[entry.key]!;
      }
    }
    for (const [key, value] of Object.entries(params)) {
      originalEnvValues.value[key] = key.endsWith('_API_KEY') ? '' : value;
    }
    llmProfiles.setActive(groupName, payload.id);
    // The inherits-from labels follow the write that just landed.
    void refreshModelRoles();
  };

  /** Lazily loads the three config files when the env tab is opened */
  const loadEnvConfig = async () => {
    if (envLoaded.value) return;
    envLoaded.value = true;
    envLoadError.value = '';
    try {
      const [models, network, env] = await Promise.all([readModelsConfig(), readNetworkConfig(), readEnvConfig()]);
      // The effective judge/role rows are decoration for the model cards — a
      // failed read must not block the tab.
      void refreshModelRoles();
      const tag = (groups: EnvGroup[], source: ConfigSource): SourcedEnvGroup[] => groups.map(g => ({ ...g, source }));
      const modelGroups = tag(models.groups || [], 'models');
      const networkGroups = tag(network.groups || [], 'network');
      const envOnly = tag(env.groups || [], 'env');
      // Canonical order: the model families, then the network groups, then what is
      // left in .env — whose catch-all "other" card stays LAST.
      const otherIndex = envOnly.findIndex(g => g.name === 'other');
      envGroups.value =
        otherIndex === -1
          ? [...modelGroups, ...networkGroups, ...envOnly]
          : [
              ...modelGroups,
              ...networkGroups,
              ...envOnly.slice(0, otherIndex),
              envOnly[otherIndex]!,
              ...envOnly.slice(otherIndex + 1)
            ];
      const snap: Record<string, string> = {};
      for (const g of envGroups.value) {
        for (const e of g.entries) snap[e.key] = e.value;
      }
      originalEnvValues.value = snap;
    } catch (e) {
      logUtil.e('[ConfigPanel] Failed to load config:', e);
      envLoadError.value = t('config.env.loadError');
      envLoaded.value = false;
    }
  };

  /**
   * Writes the diff back to each file's own endpoint.
   * @returns True on success (the caller keeps its own error surface).
   */
  const persistEnvChanges = async (): Promise<boolean> => {
    const perSource: Record<ConfigSource, Record<string, string>> = { models: {}, network: {}, env: {} };
    for (const g of envGroups.value) {
      for (const e of g.entries) {
        if (e.value !== originalEnvValues.value[e.key]) perSource[g.source][e.key] = e.value;
      }
    }
    const changedSources = (Object.keys(perSource) as ConfigSource[]).filter(
      source => Object.keys(perSource[source]).length > 0
    );
    if (changedSources.length === 0) return true;

    // MAX_TOKEN guard: pre-validate before the PUT so a sub-200K value is rejected
    // in the dialog (the backend write_models_config enforces the same floor).
    for (const source of changedSources) {
      for (const [key, value] of Object.entries(perSource[source])) {
        if ((MAX_TOKEN_GUARD_KEYS as readonly string[]).includes(key)) {
          const num = parseInt(value, 10);
          if (Number.isNaN(num) || num < MIN_REQUIRED_MAX_TOKEN) {
            envLoadError.value = t('config.env.maxTokenError', { key });
            return false;
          }
        }
      }
    }

    const writers: Record<ConfigSource, (changes: Record<string, string>) => Promise<boolean>> = {
      models: writeModelsConfig,
      network: writeNetworkConfig,
      env: writeEnvConfig
    };
    for (const source of changedSources) {
      const ok = await writers[source](perSource[source]);
      if (!ok) return false;
    }
    // Sync the snapshot to serve as the baseline for the next diff. A secret the
    // user just typed is dropped from memory/snapshot: .models now holds it and
    // the field returns to its write-only "configured" state.
    for (const g of envGroups.value) {
      for (const e of g.entries) {
        if (e.secret) {
          if (e.value.trim()) e.configured = true;
          e.value = '';
        }
        originalEnvValues.value[e.key] = e.value;
      }
    }
    void refreshModelRoles();
    return true;
  };

  /** Resets the env tab every time the dialog hides (cancel or save): reloads on next open */
  const resetEnvState = () => {
    envGroups.value = [];
    originalEnvValues.value = {};
    envLoadError.value = '';
    envLoaded.value = false;
  };

  return {
    envGroups,
    originalEnvValues,
    envLoadError,
    roleEffective,
    envLoaded,
    envHasChanges,
    groupTitle,
    downloadGroupFor,
    modelTabGroups,
    appConfigGroups,
    groupHasChanges,
    groupValues,
    configuredSecrets,
    applyModelProfile,
    loadEnvConfig,
    persistEnvChanges,
    resetEnvState
  };
}
