/**
 * Recovery: persisted Pinia stores survive a broken storage backend.
 *
 * The real `pinia-plugin-persistedstate` is installed (not mocked) so these
 * tests pin its contract: a quota-full / blocked `localStorage` must not throw
 * out of a store action, and corrupt stored JSON must hydrate to defaults.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { createApp, nextTick } from 'vue';
import { createPinia, setActivePinia } from 'pinia';
import { createPersistedState } from 'pinia-plugin-persistedstate';

import { useUiStore } from '../ui';
import { usePinnedSessionsStore } from '../pinned-sessions';
import { cover } from '../../composables/__tests__/helpers/recovery-coverage';

/**
 * Fresh pinia with the persistence plugin the Nuxt build installs.
 *
 * `pinia.use()` only queues plugins until an app installs the pinia instance
 * (`toBeInstalled`), so the test needs the same `app.use(pinia)` the SPA does.
 * @param storage Optional storage backend (defaults to window.localStorage).
 */
function freshPinia(storage?: Storage): void {
  const pinia = createPinia();
  pinia.use(createPersistedState(storage ? { storage } : {}));
  createApp({}).use(pinia);
  setActivePinia(pinia);
}

beforeEach(() => {
  window.localStorage.clear();
  freshPinia();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe('recovery: persisted store storage failures', () => {
  it('keeps the in-memory state when writing the persisted store rejects', async () => {
    // A storage whose writes are refused (quota / private mode) while reads work.
    const setItem = vi.fn(() => {
      throw new DOMException('quota exceeded', 'QuotaExceededError');
    });
    const quotaStorage = {
      getItem: (key: string) => window.localStorage.getItem(key),
      setItem,
      removeItem: (key: string) => window.localStorage.removeItem(key)
    } as unknown as Storage;
    freshPinia(quotaStorage);

    const store = useUiStore();
    expect(() => store.toggleSidebar()).not.toThrow();
    // `$subscribe` persists asynchronously; let the pre-flush watcher run.
    await nextTick();
    await new Promise(resolve => setTimeout(resolve, 0));
    expect(store.sidebarCollapsed).toBe(true);
    expect(setItem).toHaveBeenCalled();

    cover('frontend.store.persist_write_failure', {
      layer: 'frontend',
      fault: 'localStorage.setItem throws (quota / privacy mode)',
      expected: 'store state updates and the action never throws'
    });
  });

  it('hydrates a corrupt persisted store to its defaults', () => {
    window.localStorage.setItem('pinnedSessions', '{not valid json');

    const store = usePinnedSessionsStore();

    expect(store.ids).toEqual([]);
    expect(() => store.toggle('s1')).not.toThrow();
    expect(store.ids).toEqual(['s1']);
    cover('frontend.store.persist_corrupt_hydration', {
      layer: 'frontend',
      fault: 'corrupt JSON in a persisted store key',
      expected: 'hydrate defaults and keep the store usable'
    });
  });
});
