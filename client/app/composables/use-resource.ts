import { watch, type WatchOptions, type WatchSource } from 'vue';

/**
 * Thin wrapper for the recurring "watch a source, then fire-and-forget an async
 * loader" pattern in panels. Intentionally pass-through: the same watch source,
 * the same options and the same fire-and-forget call semantics are preserved —
 * no abort controller, debounce, stale-response guard or error UI is added, so
 * migrating a call site cannot change its timing or ordering.
 * @param source
 * @param loader
 * @param options
 * @param options.immediate
 * @param options.flush
 */
export function useResource(
  source: WatchSource<unknown>,
  loader: () => Promise<unknown>,
  options?: { immediate?: boolean; flush?: WatchOptions['flush'] }
): void {
  watch(source, () => void loader(), options);
}
