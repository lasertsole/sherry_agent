/**
 * Expert registry store (UI upgrade S2 → expert-team mode).
 *
 * The deterministic mock default, HTTP CRUD and fail-open fallback live in
 * ExpertTransport implementations; this store owns observable state only.
 */
import { defineStore } from 'pinia';
import { computed, ref } from 'vue';
import {
  createHttpExpertTransport,
  createMockExpertTransport,
  emptyExpertConfig,
  probeExpertBackend,
  type ExpertConfig,
  type ExpertTransport,
  type ExpertWithUsage
} from './transports/expert-transport';

export type { ExpertConfig, ExpertWithUsage } from './transports/expert-transport';

export const useExpertRegistryStore = defineStore('expert-registry', () => {
  const experts = ref<ExpertWithUsage[]>([]);
  const loading = ref(false);
  const error = ref<string | null>(null);
  /** Mock is the shipped default; a successful backend probe flips it off. */
  let transport: ExpertTransport = createMockExpertTransport();
  const mockMode = ref(true);
  const useMock = computed({
    get: () => mockMode.value,
    set: (mock: boolean) => {
      mockMode.value = mock;
      transport = mock ? createMockExpertTransport() : createHttpExpertTransport();
    }
  });

  const byName = computed(() => new Map(experts.value.map(expert => [expert.name, expert])));

  function syncMode(): void {
    useMock.value = transport.kind === 'mock';
  }

  /** A backend that disappears must not break the UI: fall back to mock data. */
  function fallbackToMock(): void {
    transport = createMockExpertTransport();
    syncMode();
  }

  async function loadAll(): Promise<void> {
    loading.value = true;
    error.value = null;
    try {
      experts.value = await transport.list();
    } catch (err) {
      error.value = String(err);
      fallbackToMock();
      experts.value = await transport.list();
    } finally {
      loading.value = false;
    }
  }

  /**
   * Probe the live registry; flip to it on success, stay on mock on failure.
   * @returns True when the live backend is active.
   */
  async function useBackend(): Promise<boolean> {
    if (!useMock.value) return true;
    if (!(await probeExpertBackend())) return false;
    transport = createHttpExpertTransport();
    syncMode();
    await loadAll();
    return true;
  }

  /**
   * Surface write failures to the store so the editor can render them.
   * @param action The CRUD transport call.
   */
  async function write(action: () => Promise<void>): Promise<void> {
    error.value = null;
    try {
      await action();
    } catch (err) {
      error.value = String(err);
      throw err;
    }
  }

  async function create(config: ExpertConfig): Promise<void> {
    await write(async () => {
      const result = await transport.create(config, experts.value);
      experts.value = result.experts;
      error.value = result.error ?? null;
    });
  }

  async function update(name: string, patch: Partial<ExpertConfig>): Promise<void> {
    await write(async () => {
      experts.value = await transport.update(name, patch, experts.value);
    });
  }

  async function remove(name: string): Promise<void> {
    await write(async () => {
      experts.value = await transport.remove(name, experts.value);
    });
  }

  /**
   * Blank form model for the create flow.
   * @returns A fresh empty ExpertConfig.
   */
  function newConfig(): ExpertConfig {
    return emptyExpertConfig();
  }

  return {
    experts,
    loading,
    error,
    useMock,
    byName,
    loadAll,
    useBackend,
    create,
    update,
    remove,
    newConfig
  };
});
