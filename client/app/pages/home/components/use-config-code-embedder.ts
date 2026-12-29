/**
 * Optional code-intel embedder status for the settings panel (extracted from
 * `ConfigPanel.vue` as part of F1). Off until the operator downloads it from
 * this panel; the backend writes an opt-in marker only after the download
 * completes. Progress arrives as `model_download_updated` WS frames; a REST
 * snapshot covers opening the panel and a socket reconnect.
 *
 * The WS helpers and bridge calls stay auto-imported so the panel's test mocks
 * and `emit('ws:model_download_updated', ...)` continue to work.
 */
import type { Ref } from 'vue';
import { onBeforeUnmount, ref } from 'vue';
import type { CodeEmbedderStatus } from '@/composables/code-embedder';
import type { ModelDownloadUpdate } from '@/composables/model-downloads';
import { logUtil } from '~/utils/log';

/** Local-scope translation function supplied by the owning panel. */
type Translate = (key: string, named?: Record<string, unknown>) => string;

/**
 * Create the code-embedder download/enable state and its WS listeners.
 * @param t Translation function from the panel's local i18n scope.
 * @param activeTabValue Currently selected config tab.
 * @returns The code-embedder state and handlers.
 */
export function useConfigCodeEmbedder(t: Translate, activeTabValue: Ref<string>) {
  const codeEmbedder = ref<CodeEmbedderStatus | null>(null);
  const codeEmbedderBusy = ref(false);
  const codeEmbedderError = ref('');
  /** Bumped by every pushed frame; a slower REST snapshot must not regress it. */
  let codeEmbedderFrameSeq = 0;

  /**
   * Human-readable model size (the status payload is bytes).
   * @param bytes Size in bytes.
   * @returns The size in a locale-stable MB string.
   */
  function formatCodeEmbedderSize(bytes: number): string {
    return `${Math.round(bytes / (1024 * 1024))} MB`;
  }

  /** Fetch the REST snapshot unless a newer WS frame has landed since the request. */
  async function refreshCodeEmbedderStatus(): Promise<void> {
    const seqAtRequest = codeEmbedderFrameSeq;
    try {
      const status = await fetchCodeEmbedderStatus();
      if (seqAtRequest !== codeEmbedderFrameSeq) return;
      if (status) codeEmbedder.value = status;
      codeEmbedderError.value = '';
    } catch (e) {
      logUtil.e('[ConfigPanel] Failed to read code embedder status:', e);
      codeEmbedderError.value = t('config.codeEmbedder.loadError');
    }
  }

  /**
   * Apply a pushed download-progress frame.
   * @param payload WS event payload carrying the code-embedder status.
   */
  function applyCodeEmbedderFrame(payload: unknown): void {
    const content = (payload as ModelDownloadUpdate<CodeEmbedderStatus> | null)?.content;
    if (content?.kind !== 'code_embedder' || !content.status) return;
    codeEmbedderFrameSeq += 1;
    codeEmbedder.value = content.status;
    codeEmbedderError.value = '';
  }

  /** Refresh the snapshot on socket reconnect while the env tab is open. */
  function refreshCodeEmbedderOnConnect(): void {
    if (activeTabValue.value === 'env') void refreshCodeEmbedderStatus();
  }

  /** Download+enable, or disable an already-enabled code embedder. */
  async function onCodeEmbedderAction(): Promise<void> {
    codeEmbedderBusy.value = true;
    codeEmbedderError.value = '';
    const seqAtRequest = codeEmbedderFrameSeq;
    try {
      const status = codeEmbedder.value?.enabled ? await disableCodeEmbedder() : await startCodeEmbedderDownload();
      if (status && seqAtRequest === codeEmbedderFrameSeq) codeEmbedder.value = status;
    } catch (e) {
      logUtil.e('[ConfigPanel] Code embedder action failed:', e);
      codeEmbedderError.value = t('config.codeEmbedder.actionError');
    } finally {
      codeEmbedderBusy.value = false;
    }
  }

  on('ws:model_download_updated', applyCodeEmbedderFrame);
  on('ws:connected', refreshCodeEmbedderOnConnect);
  onBeforeUnmount(() => {
    off('ws:model_download_updated', applyCodeEmbedderFrame);
    off('ws:connected', refreshCodeEmbedderOnConnect);
  });

  return {
    codeEmbedder,
    codeEmbedderBusy,
    codeEmbedderError,
    formatCodeEmbedderSize,
    refreshCodeEmbedderStatus,
    onCodeEmbedderAction
  };
}
