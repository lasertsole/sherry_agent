/**
 * Suppress the browser's native context menu everywhere.
 *
 * Sherry's custom right-click menus (PrimeVue ContextMenu.show) are programmatic
 * popups, not the browser default action, so preventDefault on the capture phase
 * kills only the native menu — component-level @contextmenu handlers still fire.
 *
 * Set EMA_DEV_TOOLS=1 in dev to keep right-click Inspect for debugging.
 */
export default defineNuxtPlugin(() => {
  if (typeof document === 'undefined') return;
  const env = import.meta.env as Record<string, unknown>;
  if (env.DEV && (env.EMA_DEV_TOOLS === '1' || env.VITE_EMA_DEV_TOOLS === '1')) return;
  const guard = (event: MouseEvent) => event.preventDefault();
  document.addEventListener('contextmenu', guard, { capture: true });
  import.meta.hot?.dispose(() => document.removeEventListener('contextmenu', guard, { capture: true }));
});
