/**
 * Expert-team registry store (Mode 2).
 *
 * Mock default, fail-open fallback, HTTP CRUD and session bindings live in
 * TeamTransport implementations; this store owns observable state only.
 */
import { defineStore } from 'pinia';
import { computed, ref } from 'vue';
import {
  createHttpTeamTransport,
  createMockTeamTransport,
  emptyTeamConfig,
  probeTeamBackend,
  type HostContext,
  type TeamConfig,
  type TeamSessionBinding,
  type TeamTransport
} from './transports/team-transport';

export type { HostContext, TeamConfig, TeamSessionBinding } from './transports/team-transport';

export const useTeamRegistryStore = defineStore('team-registry', () => {
  const teams = ref<TeamConfig[]>([]);
  const loading = ref(false);
  const error = ref<string | null>(null);
  let transport: TeamTransport = createMockTeamTransport();
  const mockMode = ref(true);
  const useMock = computed({
    get: () => mockMode.value,
    set: (mock: boolean) => {
      mockMode.value = mock;
      transport = mock ? createMockTeamTransport() : createHttpTeamTransport();
    }
  });
  /** Binding of the session the user is currently looking at (null = unbound). */
  const sessionBinding = ref<TeamSessionBinding | null>(null);

  const byName = computed(() => new Map(teams.value.map(team => [team.name, team])));

  function syncMode(): void {
    useMock.value = transport.kind === 'mock';
  }

  function fallbackToMock(): void {
    transport = createMockTeamTransport();
    syncMode();
  }

  async function loadAll(): Promise<void> {
    loading.value = true;
    error.value = null;
    try {
      teams.value = await transport.list();
    } catch (err) {
      error.value = String(err);
      fallbackToMock();
      teams.value = await transport.list();
    } finally {
      loading.value = false;
    }
  }

  async function useBackend(): Promise<boolean> {
    if (!useMock.value) return true;
    if (!(await probeTeamBackend())) return false;
    transport = createHttpTeamTransport();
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

  async function hostContext(name: string): Promise<HostContext | null> {
    return transport.hostContext(name, teams.value);
  }

  async function create(config: TeamConfig): Promise<void> {
    await write(async () => {
      const result = await transport.create(config, teams.value);
      teams.value = result.teams;
      error.value = result.error ?? null;
    });
  }

  async function update(name: string, patch: Partial<TeamConfig>): Promise<void> {
    await write(async () => {
      teams.value = await transport.update(name, patch, teams.value);
    });
  }

  async function remove(name: string): Promise<void> {
    await write(async () => {
      teams.value = await transport.remove(name, teams.value);
    });
  }

  /**
   * Bind a session to a team (opt-in host persona overlay).
   * @param sessionId The chat session to bind.
   * @param team The team name whose host persona applies.
   * @returns True when the live backend accepted the binding.
   */
  async function bindSession(sessionId: string, team: string): Promise<boolean> {
    const result = await transport.bindSession(sessionId, team, teams.value);
    error.value = result.error ?? null;
    if (result.binding) sessionBinding.value = result.binding;
    return result.ok;
  }

  /**
   * Read the team currently bound to a session. Returns null for an unbound or
   * stale binding; the caller decides whether to show "Unbound" or "binding expired".
   * @param sessionId
   * @returns The active binding, or null when unbound.
   */
  async function getSessionBinding(sessionId: string): Promise<TeamSessionBinding | null> {
    const result = await transport.getSessionBinding(sessionId, teams.value);
    error.value = result.error ?? null;
    if (result.ok) {
      sessionBinding.value = result.binding ?? null;
      return result.binding ?? null;
    }
    return null;
  }

  /**
   * Remove the session's team overlay.
   * @param sessionId
   * @returns True when the backend accepted the unbind.
   */
  async function unbindSession(sessionId: string): Promise<boolean> {
    const result = await transport.unbindSession(sessionId);
    error.value = result.error ?? null;
    if (result.ok) sessionBinding.value = null;
    return result.ok;
  }

  function newConfig(): TeamConfig {
    return emptyTeamConfig();
  }

  return {
    teams,
    loading,
    error,
    useMock,
    sessionBinding,
    byName,
    loadAll,
    useBackend,
    hostContext,
    create,
    update,
    remove,
    bindSession,
    getSessionBinding,
    unbindSession,
    newConfig
  };
});
