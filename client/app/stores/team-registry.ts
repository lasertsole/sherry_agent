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

/** Current session → team binding, mirrored from GET /teams/session. */
export interface TeamSessionBinding {
  session_id: string;
  team: string;
  host: string;
  host_prompt?: string;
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
  /** Binding of the session the user is currently looking at (null = unbound). */
  const sessionBinding = ref<TeamSessionBinding | null>(null);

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
      useMock.value = true;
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
    } catch (err) {
      error.value = String(err);
      return false;
    }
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
      await write(async () => {
        await fetchApiPayload({ url: '/teams', method: 'post', opts: { ...config } });
        await loadAll();
      });
    } else if (byName.value.has(config.name)) {
      error.value = `团队 ${config.name} 已存在`;
    } else {
      teams.value = [...teams.value, normalize({ ...config })];
    }
  }

  async function update(name: string, patch: Partial<TeamConfig>): Promise<void> {
    if (!useMock.value) {
      await write(async () => {
        await fetchApiPayload({ url: `/teams/${encodeURIComponent(name)}`, method: 'put', opts: patch });
        await loadAll();
      });
    } else {
      teams.value = teams.value.map(team => (team.name === name ? { ...team, ...patch } : team));
    }
  }

  async function remove(name: string): Promise<void> {
    if (!useMock.value) {
      await write(async () => {
        await fetchApiPayload({ url: `/teams/${encodeURIComponent(name)}`, method: 'delete' });
        await loadAll();
      });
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
    if (useMock.value) {
      error.value = '演示模式不会写入后端，请连接后端后再绑定团队';
      return false;
    }
    try {
      error.value = null;
      await fetchApiPayload({ url: '/teams/session', method: 'post', opts: { session_id: sessionId, team } });
      sessionBinding.value = { session_id: sessionId, team, host: byName.value.get(team)?.host ?? '' };
      return true;
    } catch (err) {
      error.value = String(err);
      return false;
    }
  }

  /**
   * Read the team currently bound to a session. Returns null for an unbound or
   * stale binding; the caller decides whether to show "未绑定" or "绑定已失效".
   * @param sessionId
   * @returns The active binding, or null when unbound.
   */
  async function getSessionBinding(sessionId: string): Promise<TeamSessionBinding | null> {
    if (useMock.value) return null;
    try {
      error.value = null;
      const res = await fetchApiPayload<{ binding: TeamSessionBinding | null }>({
        url: `/teams/session?session_id=${encodeURIComponent(sessionId)}`,
        method: 'get'
      });
      const binding = res?.binding ?? null;
      if (binding && !byName.value.has(binding.team)) binding.host_prompt = '';
      sessionBinding.value = binding;
      return binding;
    } catch (err) {
      error.value = String(err);
      return null;
    }
  }

  /**
   * Remove the session's team overlay.
   * @param sessionId
   * @returns True when the backend accepted the unbind.
   */
  async function unbindSession(sessionId: string): Promise<boolean> {
    if (useMock.value) {
      error.value = '演示模式不会写入后端，请连接后端后再解绑团队';
      return false;
    }
    try {
      error.value = null;
      await fetchApiPayload({ url: '/teams/session', method: 'delete', opts: { session_id: sessionId } });
      sessionBinding.value = null;
      return true;
    } catch (err) {
      error.value = String(err);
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
