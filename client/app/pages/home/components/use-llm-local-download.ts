/**
 * Local-model prefetch progress state machine for the built-in local entry of
 * the LLM profile manager (extracted from `LlmModelManager.vue` as part of F4).
 * The runtime downloads lazily on first use; this panel can prefetch the same
 * files and show byte progress. The worker pushes `model_download_updated`
 * frames to every live socket (no polling); a REST snapshot covers panel open
 * and socket reconnect. Stable module specifiers keep test mocks intercepting.
 */
import { onBeforeUnmount, ref, watch, type Ref } from 'vue';
/* eslint-disable @typescript-eslint/no-restricted-imports */
import { off, on } from '~/composables/mitt';
import type { LocalModelDownload, ModelDownloadUpdate } from '~/composables/model-downloads';
import { fetchModelDownloadsStatus, startModelDownload } from '~/composables/model-downloads';
/* eslint-enable @typescript-eslint/no-restricted-imports */

/** Local-scope translation function supplied by the owning panel. */
type Translate = (key: string, named?: Record<string, unknown>) => string;

/**
 * Create the local-download state, REST/WS sync and prefetch action.
 * @param t
 * @param isLocalEntrySelected
 * @param downloadFamily
 */
export function useLlmLocalDownload(t: Translate, isLocalEntrySelected: Ref<boolean>, downloadFamily: Ref<string>) {
  const localDownload = ref<LocalModelDownload | null>(null);
  const localDownloadBusy = ref(false);
  const localDownloadError = ref('');
  /** Bumped by every pushed frame; a slower REST snapshot must not regress it. */
  let localFrameSeq = 0;

  /**
   * Human-readable bytes for the download line.
   * @param bytes
   */
  function formatDownloadSize(bytes: number): string {
    if (bytes >= 1024 ** 3) return `${(bytes / 1024 ** 3).toFixed(1)} GB`;
    return `${Math.max(0, Math.round(bytes / 1024 ** 2))} MB`;
  }

  async function refreshLocalDownload(): Promise<void> {
    if (!isLocalEntrySelected.value) return;
    const seqAtRequest = localFrameSeq;
    try {
      const payload = await fetchModelDownloadsStatus();
      // A frame that arrived while the request was in flight is newer.
      if (seqAtRequest !== localFrameSeq) return;
      localDownload.value = payload?.models?.[downloadFamily.value] ?? null;
      localDownloadError.value = '';
    } catch {
      localDownloadError.value = t('config.llm.localDownloadError');
    }
  }

  function applyLocalDownloadFrame(payload: unknown): void {
    const content = (payload as ModelDownloadUpdate | null)?.content;
    if (content?.kind !== 'local' || content.family !== downloadFamily.value || !content.status) return;
    localFrameSeq += 1;
    localDownload.value = content.status;
    localDownloadError.value = '';
  }

  function refreshOnSocketConnect(): void {
    if (isLocalEntrySelected.value) void refreshLocalDownload();
  }

  async function downloadLocalModel(): Promise<void> {
    localDownloadBusy.value = true;
    localDownloadError.value = '';
    const seqAtRequest = localFrameSeq;
    try {
      const state = await startModelDownload(downloadFamily.value);
      if (state && seqAtRequest === localFrameSeq) localDownload.value = state;
    } catch {
      localDownloadError.value = t('config.llm.localDownloadError');
    } finally {
      localDownloadBusy.value = false;
    }
  }

  watch(
    isLocalEntrySelected,
    selected => {
      if (selected) void refreshLocalDownload();
    },
    { immediate: true }
  );
  on('ws:model_download_updated', applyLocalDownloadFrame);
  on('ws:connected', refreshOnSocketConnect);
  onBeforeUnmount(() => {
    off('ws:model_download_updated', applyLocalDownloadFrame);
    off('ws:connected', refreshOnSocketConnect);
  });

  return {
    localDownload,
    localDownloadBusy,
    localDownloadError,
    formatDownloadSize,
    downloadLocalModel
  };
}
