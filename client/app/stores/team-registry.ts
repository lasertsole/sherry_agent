/**
 * Expert-team registry store (Mode 2).
 *
 * Mirrors the expert-registry store: a deterministic mock default with a
 * fail-open fallback, and `useBackend()` to activate the live `/teams` CRUD
 * surface. A team is a named roster (host persona + references to registered
 * experts by name); the host persona is applied to a session via the
 * `/teams/session` binding, not here.
 */
import { defineStore } from 'pinia';
import { computed, ref } from 'vue';

export interface TeamConfig {
  name: string;
  description: string;
  host: string;
  members: string[];
  reusable: boolean;
}

export interface HostContext {
  team: string;
  host: string;
  host_prompt: string;
  reusable: boolean;
  members: Array<Record<string, unknown>>;
  missing: string[];
}

const MOCK_SEED: TeamConfig[] = [
  {
    name: 'web-team',
    description: 'Build and review a web app',
    host: 'coordinator',
    members: ['frontend-expert', 'reviewer-expert'],
    reusable: true
  }
];

const emptyConfig = (): TeamConfig => ({
  name: '',
  description: '',
  host: 'coordinator',
  members: [],
  reusable: true
});

export const useTeamRegistryStore = defineStore('team-registry', () => {
  const teams = ref<TeamConfig[]>([]);
  const loading = ref(false);
  const error = ref<string | null>(null);
  const useMock = ref(true);

  const byName = computed(() => new Map(teams.value.map(team => [team.name, team])));

  function normalize(item: Partial<TeamConfig> & { name: string }): TeamConfig {
    return {
      ...emptyConfig(),
      ...item,
      members: Array.isArray(item.members) ? item.members : []
    };
  }

  async function loadAll(): Promise<void> {
    loading.value = true;
    error.value = null;
    try {
      if (useMock.value) {
        teams.value = MOCK_SEED.map(team => ({ ...team, members: [...team.members] }));
        return;
      }
      const res = await fetchApiPayload<{ teams: Array<Partial<TeamConfig> & { name: string }> }>({
        url: '/teams',
        method: 'get'
      });
      teams.value = (res?.teams ?? []).map(normalize);
    } catch (err) {
      error.value = String(err);
      teams.value = MOCK_SEED.map(team => ({ ...team, members: [...team.members] }));
    } finally {
      loading.value = false;
    }
  }

  async function useBackend(): Promise<boolean> {
    if (!useMock.value) return true;
    try {
      const res = await fetchApiPayload<{ teams: unknown[] }>({ url: '/teams', method: 'get' });
      if (!res || !Array.isArray(res.teams)) return false;
      useMock.value = false;
      await loadAll();
      return true;
    } catch {
      return false;
    }
  }

  async function hostContext(name: string): Promise<HostContext | null> {
    if (useMock.value) {
      const team = byName.value.get(name);
      if (!team) return null;
      return {
        team: name,
        host: team.host,
        host_prompt: 'Coordinate the team; do not do members’ work yourself.',
        reusable: team.reusable,
        members: team.members.map(member => ({ name: member })),
        missing: []
      };
    }
    try {
      const res = await fetchApiPayload<{ context: HostContext }>({
        url: `/teams/host-context?id=${encodeURIComponent(name)}`,
        method: 'get'
      });
      return res?.context ?? null;
    } catch {
      return null;
    }
  }

  async function create(config: TeamConfig): Promise<void> {
    if (!useMock.value) {
      await fetchApiPayload({ url: '/teams', method: 'post', opts: { ...config } });
      await loadAll();
    } else if (!byName.value.has(config.name)) {
      teams.value = [...teams.value, normalize({ ...config })];
    }
  }

  async function update(name: string, patch: Partial<TeamConfig>): Promise<void> {
    if (!useMock.value) {
      await fetchApiPayload({ url: `/teams/${encodeURIComponent(name)}`, method: 'put', opts: patch });
      await loadAll();
    } else {
      teams.value = teams.value.map(team => (team.name === name ? { ...team, ...patch } : team));
    }
  }

  async function remove(name: string): Promise<void> {
    if (!useMock.value) {
      await fetchApiPayload({ url: `/teams/${encodeURIComponent(name)}`, method: 'delete' });
      await loadAll();
    } else {
      teams.value = teams.value.filter(team => team.name !== name);
    }
  }

  /**
   * Bind a session to a team (opt-in host persona overlay).
   * @param sessionId The chat session to bind.
   * @param team The team name whose host persona applies.
   * @returns True when the live backend accepted the binding.
   */
  async function bindSession(sessionId: string, team: string): Promise<boolean> {
    if (useMock.value) return false;
    try {
      await fetchApiPayload({ url: '/teams/session', method: 'post', opts: { session_id: sessionId, team } });
      return true;
    } catch {
      return false;
    }
  }

  function newConfig(): TeamConfig {
    return emptyConfig();
  }

  return {
    teams,
    loading,
    error,
    useMock,
    byName,
    loadAll,
    useBackend,
    hostContext,
    create,
    update,
    remove,
    bindSession,
    newConfig
  };
});
