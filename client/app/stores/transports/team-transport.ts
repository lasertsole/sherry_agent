/**
 * Expert-team registry transport strategy. Mock is the shipped default and the
 * fail-open fallback; HTTP is activated by a successful backend probe.
 */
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

export interface TeamWriteResult {
  teams: TeamConfig[];
  error?: string;
}

export interface TeamSessionResult {
  ok: boolean;
  binding?: TeamSessionBinding | null;
  error?: string;
}

export interface TeamTransport {
  readonly kind: 'mock' | 'http';
  list(): Promise<TeamConfig[]>;
  create(config: TeamConfig, current: TeamConfig[]): Promise<TeamWriteResult>;
  update(name: string, patch: Partial<TeamConfig>, current: TeamConfig[]): Promise<TeamConfig[]>;
  remove(name: string, current: TeamConfig[]): Promise<TeamConfig[]>;
  hostContext(name: string, current: TeamConfig[]): Promise<HostContext | null>;
  bindSession(sessionId: string, team: string, current: TeamConfig[]): Promise<TeamSessionResult>;
  getSessionBinding(sessionId: string, current: TeamConfig[]): Promise<TeamSessionResult>;
  unbindSession(sessionId: string): Promise<TeamSessionResult>;
}

export function emptyTeamConfig(): TeamConfig {
  return { name: '', description: '', host: 'coordinator', members: [], reusable: true };
}

export function normalizeTeam(item: Partial<TeamConfig> & { name: string }): TeamConfig {
  return { ...emptyTeamConfig(), ...item, members: Array.isArray(item.members) ? item.members : [] };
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

function cloneSeed(): TeamConfig[] {
  return MOCK_SEED.map(team => ({ ...team, members: [...team.members] }));
}

export function createMockTeamTransport(): TeamTransport {
  return {
    kind: 'mock',
    async list() {
      return cloneSeed();
    },
    async create(config, current) {
      if (current.some(team => team.name === config.name)) {
        return { teams: current, error: `团队 ${config.name} 已存在` };
      }
      return { teams: [...current, normalizeTeam({ ...config })] };
    },
    async update(name, patch, current) {
      return current.map(team => (team.name === name ? { ...team, ...patch } : team));
    },
    async remove(name, current) {
      return current.filter(team => team.name !== name);
    },
    async hostContext(name, current) {
      const team = current.find(item => item.name === name);
      if (!team) return null;
      return {
        team: name,
        host: team.host,
        host_prompt: 'Coordinate the team; do not do members’ work yourself.',
        reusable: team.reusable,
        members: team.members.map(member => ({ name: member })),
        missing: []
      };
    },
    async bindSession() {
      return { ok: false, error: '演示模式不会写入后端，请连接后端后再绑定团队' };
    },
    async getSessionBinding() {
      return { ok: true, binding: null };
    },
    async unbindSession() {
      return { ok: false, error: '演示模式不会写入后端，请连接后端后再解绑团队' };
    }
  };
}

export async function probeTeamBackend(): Promise<boolean> {
  try {
    const res = await fetchApiPayload<{ teams: unknown[] }>({ url: '/teams', method: 'get' });
    return Boolean(res && Array.isArray(res.teams));
  } catch {
    return false;
  }
}

export function createHttpTeamTransport(): TeamTransport {
  return {
    kind: 'http',
    async list() {
      const res = await fetchApiPayload<{ teams: Array<Partial<TeamConfig> & { name: string }> }>({
        url: '/teams',
        method: 'get'
      });
      return (res?.teams ?? []).map(normalizeTeam);
    },
    async create(config) {
      await fetchApiPayload({ url: '/teams', method: 'post', opts: { ...config } });
      return { teams: await this.list() };
    },
    async update(name, patch) {
      await fetchApiPayload({ url: `/teams/${encodeURIComponent(name)}`, method: 'put', opts: patch });
      return this.list();
    },
    async remove(name) {
      await fetchApiPayload({ url: `/teams/${encodeURIComponent(name)}`, method: 'delete' });
      return this.list();
    },
    async hostContext(name) {
      try {
        const res = await fetchApiPayload<{ context: HostContext }>({
          url: `/teams/host-context?id=${encodeURIComponent(name)}`,
          method: 'get'
        });
        return res?.context ?? null;
      } catch {
        return null;
      }
    },
    async bindSession(sessionId, team, current) {
      try {
        await fetchApiPayload({ url: '/teams/session', method: 'post', opts: { session_id: sessionId, team } });
        return {
          ok: true,
          binding: { session_id: sessionId, team, host: current.find(item => item.name === team)?.host ?? '' }
        };
      } catch (err) {
        return { ok: false, error: String(err) };
      }
    },
    async getSessionBinding(sessionId, current) {
      try {
        const res = await fetchApiPayload<{ binding: TeamSessionBinding | null }>({
          url: `/teams/session?session_id=${encodeURIComponent(sessionId)}`,
          method: 'get'
        });
        const binding = res?.binding ?? null;
        if (binding && !current.some(item => item.name === binding.team)) binding.host_prompt = '';
        return { ok: true, binding };
      } catch (err) {
        return { ok: false, error: String(err) };
      }
    },
    async unbindSession(sessionId) {
      try {
        await fetchApiPayload({ url: '/teams/session', method: 'delete', opts: { session_id: sessionId } });
        return { ok: true, binding: null };
      } catch (err) {
        return { ok: false, error: String(err) };
      }
    }
  };
}
