/**
 * Chat-area background settings and 1:1/window-ratio crop flow for the
 * settings panel (extracted from `ConfigPanel.vue` as part of F1).
 *
 * The background image is saved locally on the frontend only: written to the
 * single global row in Dexie (GLOBAL_SESSION_KEY), for the main chat page to
 * read and render under light/dark themes (photo + themed overlay). After an
 * image is selected, the crop dialog opens and outputs at the **actual aspect
 * ratio of the current chat window/screen** so it fits any ratio (16:9,
 * 16:10, 3:2, 21:9…); the ratio/size are snapshotted once when the dialog
 * opens so the crop box does not jump while the window is dragged.
 */
import type { Ref } from 'vue';
import { computed, onBeforeUnmount, onMounted, ref } from 'vue';
import { storeToRefs } from 'pinia';
import { useChatBackgroundStore } from '~/stores/chat-background';
import { logUtil } from '~/utils/log';

/** Local-scope translation function supplied by the owning panel. */
type Translate = (key: string, named?: Record<string, unknown>) => string;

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
 * Create the background state, preview overlay and crop dialog bindings.
 * @param t Translation function from the panel's local i18n scope.
 * @param loading Panel loading flag, set around the background read.
 * @returns The background state, crop handlers and shared store helpers.
 */
export function useConfigBackground(t: Translate, loading: Ref<boolean>) {
  /** Global chat-area background singleton: setBackground updates the reactive state and persists it synchronously. */
  const chatBackgroundStore = useChatBackgroundStore();
  const { backgroundOpacity } = storeToRefs(chatBackgroundStore);
  const setBackground = chatBackgroundStore.setBackground;

  const backgroundUrl = ref('');
  const originalBackgroundUrl = ref('');
  /** Overlay opacity (0-100 integer, light=white / dark=black). Local edit state: snapshotted from the singleton when opened. */
  const backgroundOpacityValue = ref(0);

  const colorMode = useColorMode();

  /**
   * Preview overlay style: identical to the real chat-area overlay — light=white /
   * dark=black, with opacity tracking the slider in real time, letting users see
   * the true effect of "dragging the slider fades the photo to white/black".
   */
  const backgroundPreviewOverlayStyle = computed(() => {
    const overlayColor = colorMode.value === 'light' ? '#ffffff' : '#000000';
    return {
      backgroundColor: overlayColor,
      opacity: (backgroundOpacityValue.value || 0) / 100
    };
  });

  /** Reactive window size (window is not reactive, so a ref + resize listener drives the placeholder's aspect ratio). */
  const windowSize = ref(getWindowSize());

  /**
   * Read the current window's logical dimensions.
   * @returns The width and height in CSS pixels.
   */
  function getWindowSize(): { width: number; height: number } {
    if (typeof window === 'undefined') return { width: 1920, height: 1080 };
    return { width: window.innerWidth, height: window.innerHeight };
  }

  /** Refresh the reactive window dimensions on resize. */
  function onWindowResize(): void {
    windowSize.value = getWindowSize();
  }

  onMounted(() => window.addEventListener('resize', onWindowResize));
  onBeforeUnmount(() => window.removeEventListener('resize', onWindowResize));

  /** Empty-state background placeholder box aspect ratio == current window aspect ratio. */
  const backgroundAspect = computed(() => {
    const innerW = windowSize.value.width;
    const innerH = windowSize.value.height;
    return Number((innerW / innerH).toFixed(4));
  });

  // ── Image crop handling (background only) ───────────────────────────────
  const cropVisible = ref(false);
  const cropSource = ref('');
  /** Crop box aspect ratio and output size (snapshotted when the crop box opens). */
  const cropAspectRatio = ref(1);
  const cropOutput = ref({ width: 512, height: 512 });

  /**
   * Background crop size: generated from the current window's physical pixels
   * (aspect ratio == chat window aspect ratio) so any screen gets a sharp full fill.
   * @returns The crop dimensions for the current window.
   */
  const getBackgroundCrop = (): { width: number; height: number } => {
    const dpr = (typeof window !== 'undefined' && window.devicePixelRatio) || 1;
    const innerW = (typeof window !== 'undefined' && window.innerWidth) || 1920;
    const innerH = (typeof window !== 'undefined' && window.innerHeight) || 1080;
    const w = Math.max(512, Math.round(innerW * dpr));
    const h = Math.max(288, Math.round(innerH * dpr));
    return { width: w, height: h };
  };

  /** Crop dialog title. */
  const cropTitle = computed(() => t('config.background.cropTitle'));

  /**
   * Open the crop dialog after a background image is selected; only the cropped result becomes the background.
   * @param file Uploaded image file.
   */
  const openCrop = async (file: File): Promise<void> => {
    try {
      // Snapshot the crop ratio/output size when the dialog opens: background adapts to the current window ratio
      const { width, height } = getBackgroundCrop();
      cropAspectRatio.value = width / height;
      cropOutput.value = { width, height };
      cropSource.value = await readFileAsDataUrl(file);
      cropVisible.value = true;
    } catch (e) {
      logUtil.e('[ConfigPanel] Image read failed:', e);
    }
  };

  /**
   * Apply the cropped result as the background.
   * @param dataUrl Cropped image data URL.
   */
  const onCropConfirmed = (dataUrl: string): void => {
    backgroundUrl.value = dataUrl;
    cropVisible.value = false;
  };

  /**
   * Handler for the background FileUpload select event.
   * @param event FileUpload select payload.
   * @param event.files Selected files.
   */
  const onBackgroundSelect = (event: { files: File[] }): void => {
    const file = event.files?.[0];
    if (!file) return;
    void openCrop(file);
  };

  /**
   * Localized label for the background FileUpload (`#filelabel` slot, replacing
   * the browser-native "No file chosen"): file selected → show the file name;
   * background already set → prompt that a background exists; otherwise →
   * prompt to upload a new background.
   * @param files Selected files from the FileUpload event.
   * @returns The label for the active locale.
   */
  const fileLabelText = (files: File[]): string => {
    if (files.length > 0) return files[0]?.name ?? '';
    if (backgroundUrl.value) return t('config.background.current');
    return t('config.background.noFileChosen');
  };

  /** Load the global background config from local Dexie (falls back to empty string + opacity 0 when unset). */
  const loadContent = async (): Promise<void> => {
    loading.value = true;
    try {
      const bgConfig = (await readBackgroundConfig()) ?? { backgroundUrl: '', backgroundOpacity: 0 };
      backgroundUrl.value = bgConfig.backgroundUrl;
      originalBackgroundUrl.value = bgConfig.backgroundUrl;
      backgroundOpacityValue.value = bgConfig.backgroundOpacity;
    } catch (e) {
      logUtil.e('[ConfigPanel] Failed to load content:', e);
    } finally {
      loading.value = false;
    }
  };

  return {
    backgroundUrl,
    originalBackgroundUrl,
    backgroundOpacityValue,
    backgroundOpacity,
    setBackground,
    backgroundPreviewOverlayStyle,
    backgroundAspect,
    cropVisible,
    cropSource,
    cropAspectRatio,
    cropOutput,
    cropTitle,
    onBackgroundSelect,
    fileLabelText,
    onCropConfirmed,
    loadContent
  };
}
