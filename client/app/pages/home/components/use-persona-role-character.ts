/**
 * Role names / avatars and the 1:1 avatar crop flow for the persona panel
 * (extracted from `PersonaPanel.vue` as part of F1). The role statement
 * `ROLE.md` is composed one-way from these names when the preset is applied.
 *
 * `DEFAULT_CACHED_CHARACTER` stays auto-imported so test mocks of
 * `@/composables/db` keep supplying the shipped defaults.
 */
import { ref } from 'vue';
import type { PresetCharacter } from '@/composables/db';
import { logUtil } from '~/utils/log';

/** Local-scope translation function supplied by the owning panel. */
type Translate = (key: string, named?: Record<string, unknown>) => string;

/**
 * Create the role-character state and the avatar crop handlers.
 * @param t Translation function from the panel's local i18n scope.
 * @returns The role-character state and avatar handlers.
 */
export function usePersonaRoleCharacter(t: Translate) {
  const charAssistant = ref({ name: DEFAULT_CACHED_CHARACTER.aiName, avatar: DEFAULT_CACHED_CHARACTER.aiAvatar });
  const charUser = ref({ name: DEFAULT_CACHED_CHARACTER.userName, avatar: DEFAULT_CACHED_CHARACTER.userAvatar });
  /** Snapshot of the loaded character (Dexie writes only happen when something changed). */
  const originalChar = ref<PresetCharacter>({
    aiName: DEFAULT_CACHED_CHARACTER.aiName,
    aiAvatar: DEFAULT_CACHED_CHARACTER.aiAvatar,
    userName: DEFAULT_CACHED_CHARACTER.userName,
    userAvatar: DEFAULT_CACHED_CHARACTER.userAvatar
  });

  // Avatar crop state (1:1; the crop dialog itself is shared with the background editor)
  const cropVisible = ref(false);
  const cropSource = ref('');
  const cropTarget = ref<'user' | 'assistant'>('user');

  /**
   * The role names + avatars as one snapshot (the preset's `character` block).
   * @returns The current role state.
   */
  const buildPresetCharacter = (): PresetCharacter => ({
    aiName: charAssistant.value.name,
    aiAvatar: charAssistant.value.avatar,
    userName: charUser.value.name,
    userAvatar: charUser.value.avatar
  });

  /**
   * Current role state from a preset / the defaults / the loaded profile.
   * @param character Role names + avatars to load into the tab.
   */
  const fillCharacter = (character: PresetCharacter): void => {
    charAssistant.value = { name: character.aiName, avatar: character.aiAvatar };
    charUser.value = { name: character.userName, avatar: character.userAvatar };
  };

  /**
   * Localized label for the avatar FileUpload (`#filelabel` slot, replacing the
   * browser-native "No file chosen"): file selected → its name; otherwise the prompt.
   * @param files Selected files from the FileUpload event.
   * @returns The label text for the upload row.
   */
  const avatarFileLabel = (files: File[]): string => {
    if (files.length > 0) return files[0]?.name ?? '';
    return t('config.role.noFileChosen');
  };

  /**
   * Reads an uploaded image file as a base64 data URL.
   * @param file Image file to read.
   * @returns The data URL, or '' when the reader produced no string.
   */
  const readFileAsDataUrl = (file: File): Promise<string> =>
    new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(typeof reader.result === 'string' ? reader.result : '');
      reader.onerror = () => reject(reader.error);
      reader.readAsDataURL(file);
    });

  /**
   * Open the 1:1 crop dialog for an avatar pick.
   * @param target Which role the avatar belongs to.
   * @param file Uploaded image file.
   */
  const openAvatarCrop = async (target: 'user' | 'assistant', file: File): Promise<void> => {
    try {
      cropTarget.value = target;
      cropSource.value = await readFileAsDataUrl(file);
      cropVisible.value = true;
    } catch (e) {
      logUtil.e('[PersonaPanel] Image read failed:', e);
    }
  };

  /**
   * Handler for the user-role avatar FileUpload select event.
   * @param event FileUpload select payload.
   * @param event.files Selected files.
   */
  const onUserAvatarSelect = (event: { files: File[] }): void => {
    const file = event.files?.[0];
    if (!file) return;
    void openAvatarCrop('user', file);
  };

  /**
   * Handler for the assistant-role avatar FileUpload select event.
   * @param event FileUpload select payload.
   * @param event.files Selected files.
   */
  const onAssistAvatarSelect = (event: { files: File[] }): void => {
    const file = event.files?.[0];
    if (!file) return;
    void openAvatarCrop('assistant', file);
  };

  /**
   * Apply the crop result to the role the dialog was opened for.
   * @param dataUrl Cropped image data URL.
   */
  const onCropConfirmed = (dataUrl: string): void => {
    if (cropTarget.value === 'user') {
      charUser.value.avatar = dataUrl;
    } else {
      charAssistant.value.avatar = dataUrl;
    }
    cropVisible.value = false;
  };

  /** Reset the role tab to the built-in default names + avatars (mirrors Restore Default). */
  const restoreRoleDefault = (): void => {
    fillCharacter({ ...DEFAULT_CACHED_CHARACTER });
  };

  /**
   * Clear ONE role's avatar back to the neutral placeholder ("reset to the
   * default avatar"): the field becomes empty — an empty avatar means "no avatar
   * of its own" and every render site falls back to the auto-imported
   * `DEFAULT_PLACEHOLDER_AVATAR` gray silhouette. The name is left untouched, so
   * this is the per-avatar sibling of Restore Default.
   * @param target Which role the avatar belongs to.
   */
  const resetAvatar = (target: 'user' | 'assistant'): void => {
    if (target === 'user') {
      charUser.value.avatar = '';
      return;
    }
    charAssistant.value.avatar = '';
  };

  return {
    charAssistant,
    charUser,
    originalChar,
    cropVisible,
    cropSource,
    cropTarget,
    buildPresetCharacter,
    fillCharacter,
    avatarFileLabel,
    onUserAvatarSelect,
    onAssistAvatarSelect,
    openAvatarCrop,
    onCropConfirmed,
    restoreRoleDefault,
    resetAvatar
  };
}
