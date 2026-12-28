/**
 * The global context-menu guard: capture-phase preventDefault kills only the
 * browser's native menu, leaving component @contextmenu handlers intact.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';

const listeners: Array<(event: MouseEvent) => void> = [];
let addSpy: ReturnType<typeof vi.spyOn> | undefined;

async function loadPlugin(): Promise<() => void> {
  vi.stubGlobal('defineNuxtPlugin', (fn: unknown) => fn);
  const mod = await import('@/plugins/context-menu-guard');
  return mod.default as () => void;
}

describe('plugins/context-menu-guard', () => {
  beforeEach(() => {
    vi.resetModules();
    vi.unstubAllEnvs();
    addSpy = vi.spyOn(document, 'addEventListener');
  });

  afterEach(() => {
    for (const listener of listeners) {
      document.removeEventListener('contextmenu', listener, { capture: true });
    }
    listeners.length = 0;
    addSpy?.mockRestore();
    vi.unstubAllEnvs();
    vi.unstubAllGlobals();
  });

  it('registers a capture-phase guard that prevents the native menu', async () => {
    const plugin = await loadPlugin();
    plugin();

    const call = addSpy?.mock.calls.find(([type]) => type === 'contextmenu');
    expect(call?.[2]).toEqual({ capture: true });
    if (call) listeners.push(call[1] as (event: MouseEvent) => void);

    const event = new MouseEvent('contextmenu', { bubbles: true, cancelable: true });
    document.dispatchEvent(event);
    expect(event.defaultPrevented).toBe(true);
  });

  it('keeps right-click Inspect available when EMA_DEV_TOOLS=1 in dev', async () => {
    vi.stubEnv('DEV', true);
    vi.stubEnv('EMA_DEV_TOOLS', '1');
    const plugin = await loadPlugin();
    plugin();

    expect(addSpy?.mock.calls.some(([type]) => type === 'contextmenu')).toBe(false);
  });
});
