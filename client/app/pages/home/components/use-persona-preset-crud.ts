/**
 * Built-in / user persona preset selection, CRUD and name-dialog state machine
 * (extracted from `PersonaPanel.vue` as part of F2). The panel owns the editor
 * tabs and applies the payload; this composable owns which preset is loaded and
 * how presets are created / overwritten / deleted.
 *
 * Editor-side collaborators are injected as a DI seam so the state machine can
 * be tested without mounting the full panel. Bridge helpers (`usePersonaPresets`,
 * `useConfirm`, `readSystemPromptTemplate`, `builtinPayload`, toasts) stay
 * auto-imported so the panel's test mocks continue to intercept them.
 */
import { ref, type Ref } from 'vue';
import type { PersonaPreset, PresetCharacter } from '@/composables/db';
import type { AgentConfig } from '@/composables/bridge/agent-config';
import type { SessionModelProfile } from '@/composables/bridge/session';
import { ENV_MODEL_ID } from '~/stores/session-model';
import { logUtil } from '~/utils/log';

/** Local-scope translation function supplied by the owning panel. */
type Translate = (key: string, named?: Record<string, unknown>) => string;

/** Collaborators supplied by the panel to bridge the preset state with the editor. */
export interface PersonaPresetCrudDeps {
  t: Translate;
  locale: Ref<string>;
  actionEnabled: Ref<boolean>;
  loading: Ref<boolean>;
  restoring: Ref<boolean>;
  saving: Ref<boolean>;
  agentMainModel: Ref<string>;
  loadCatalog: () => Promise<void>;
  buildPresetContent: () => Record<string, string>;
  buildPresetCharacter: () => PresetCharacter;
  buildAgentDraft: () => AgentConfig;
  agentMainModelProfile: () => SessionModelProfile | null;
  fillTabs: (content: Record<string, string>) => void;
  fillCharacter: (character: PresetCharacter) => void;
  fillAgentDraft: (agent: AgentConfig | undefined) => void;
}

/**
 * Create the preset selection/CRUD state machine.
 * @param deps Editor-side collaborators injected by the owning panel.
 * @returns Preset state, dialog state and selection/CRUD handlers.
 */
export function usePersonaPresetCrud(deps: PersonaPresetCrudDeps) {
  const {
    t,
    locale,
    actionEnabled,
    loading,
    restoring,
    saving,
    agentMainModel,
    loadCatalog,
    buildPresetContent,
    buildPresetCharacter,
    buildAgentDraft,
    agentMainModelProfile,
    fillTabs,
    fillCharacter,
    fillAgentDraft
  } = deps;

  // editingPresetId = the user preset currently loaded into the editor
  // (null = built-in / new mode); activeBuiltin = which virtual built-in entry
  // is loaded. The DEFAULT preset (Full) starts highlighted; the list itself
  // (BUILTIN_PRESETS + the saved presets) is defined in the shared catalogue, so
  // the new-session dialog and the top-bar viewer render the identical order.
  const editingPresetId = ref<number | null>(null);
  const activeBuiltin = ref<BuiltinPresetId | null>(DEFAULT_PRESET_ID);

  // Name dialog (save current content as a new preset) state.
  const showNameDialog = ref(false);
  const presetName = ref('');
  const nameError = ref<'' | 'duplicate' | 'required'>('');

  // Shared preset list singleton (auto-refreshes on first use).
  const { presets, create, update, remove } = usePersonaPresets();
  const confirm = useConfirm();

  /** Reset the dialog's preset state (called when the panel opens). */
  const resetPresetState = () => {
    editingPresetId.value = null;
    activeBuiltin.value = 'sherry';
    showNameDialog.value = false;
    presetName.value = '';
  };

  /**
   * Click a built-in entry: load its shipped template through the shared catalogue
   * (the same payload the new-session dialog and the top-bar viewer use).
   * - Pure → nobody named, no persona content, and only the required tools;
   * - Companion / Full → the full language template plus the default names/avatars
   *   (Companion also pins the orchestration surfaces off).
   * @param id
   */
  const selectBuiltin = async (id: BuiltinPresetId) => {
    if (restoring.value || loading.value) return;
    restoring.value = true;
    try {
      // The catalogue feeds Pure / Companion's agent block; it is fetched once per
      // process (the panel already awaited it during load, so this is a cache hit).
      await loadCatalog();
      const template = await readSystemPromptTemplate(locale.value);
      const payload = builtinPayload(id, template, t);
      fillTabs(payload.content);
      fillCharacter(payload.character);
      fillAgentDraft(payload.agent);
      agentMainModel.value = payload.mainModel?.id ?? ENV_MODEL_ID;
      editingPresetId.value = null;
      activeBuiltin.value = id;
    } catch (e) {
      logUtil.e('[PersonaPanel] Failed to load persona template:', e);
    } finally {
      restoring.value = false;
    }
  };

  /**
   * Click a user preset entry: load its content into all tabs and enter edit mode.
   * @param preset
   */
  const selectPreset = (preset: PersonaPreset) => {
    if (loading.value || restoring.value || preset.id === undefined) return;
    fillTabs(preset.content);
    // Presets saved before the role tab existed carry no character block: leave
    // the current roles untouched rather than silently resetting them.
    if (preset.character) fillCharacter(preset.character);
    // Same tolerance for the agent block: an old preset = every default.
    fillAgentDraft(preset.agent);
    // Same tolerance for the model: an old preset leaves the picker at "follow env".
    agentMainModel.value = preset.main_model?.id ?? ENV_MODEL_ID;
    editingPresetId.value = preset.id;
    activeBuiltin.value = null;
  };

  /** Direct-overwrite path for Save Preset while editing a user preset. */
  const overwriteEditingPreset = async () => {
    const id = editingPresetId.value;
    if (id === null) return;
    saving.value = true;
    try {
      const ok = await update(
        id,
        buildPresetContent(),
        buildPresetCharacter(),
        buildAgentDraft(),
        agentMainModelProfile()
      );
      if (ok) {
        toastSuccess(t('config.persona.preset.toast.presetSaved'));
      } else {
        toastError(t('config.persona.preset.toast.presetSaveFailed'));
      }
    } finally {
      saving.value = false;
    }
  };

  /**
   * Click Save Preset:
   * - editing an existing preset → overwrite it directly (no name dialog);
   * - otherwise (default/new mode) → open the name dialog to save as a new preset.
   */
  const savePreset = () => {
    if (!actionEnabled.value) return;
    if (editingPresetId.value !== null) {
      void overwriteEditingPreset();
    } else {
      presetName.value = '';
      nameError.value = '';
      showNameDialog.value = true;
    }
  };

  /** Confirm the name dialog: create a new preset (duplicate → inline error, dialog stays open). */
  const confirmSavePreset = async () => {
    if (saving.value || !showNameDialog.value) return;
    const name = presetName.value.trim();
    if (!name) {
      nameError.value = 'required';
      return;
    }
    saving.value = true;
    try {
      const result = await create(
        name,
        buildPresetContent(),
        buildPresetCharacter(),
        buildAgentDraft(),
        agentMainModelProfile()
      );
      if (result.ok) {
        showNameDialog.value = false;
        // The just-created preset becomes the edited one (its entry is highlighted).
        editingPresetId.value = result.id;
        activeBuiltin.value = null;
        toastSuccess(t('config.persona.preset.toast.presetSaved'));
      } else if (result.reason === 'duplicate') {
        nameError.value = 'duplicate';
      } else {
        toastError(t('config.persona.preset.toast.presetSaveFailed'));
      }
    } finally {
      saving.value = false;
    }
  };

  /**
   * Actual delete executor (triggered by the confirmation dialog accept callback).
   * @param preset
   */
  const doRemovePreset = async (preset: PersonaPreset) => {
    const id = preset.id;
    if (id === undefined) return;
    const ok = await remove(id);
    if (!ok) return;
    toastSuccess(t('config.persona.preset.toast.presetDeleted'));
    if (editingPresetId.value === id) {
      // The deleted preset was being edited: reset the edit state (no entry highlighted).
      editingPresetId.value = null;
      activeBuiltin.value = null;
    }
  };

  /**
   * Delete a preset after a second confirmation.
   * @param preset
   */
  const requestDeletePreset = (preset: PersonaPreset) => {
    if (preset.id === undefined) return;
    confirm.require({
      header: t('config.persona.preset.confirmDelete.title'),
      message: t('config.persona.preset.confirmDelete.message', { name: preset.name }),
      acceptProps: { label: t('common.delete'), severity: 'danger', icon: 'pi pi-trash' },
      rejectProps: { label: t('config.cancel'), severity: 'secondary' },
      accept: () => {
        void doRemovePreset(preset);
      }
    });
  };

  return {
    editingPresetId,
    activeBuiltin,
    showNameDialog,
    presetName,
    nameError,
    presets,
    resetPresetState,
    selectBuiltin,
    selectPreset,
    savePreset,
    confirmSavePreset,
    requestDeletePreset
  };
}
