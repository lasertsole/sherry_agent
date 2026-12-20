/**
 * Expert registry transport strategy. Mock is the shipped default and the
 * fail-open fallback; HTTP is activated by a successful backend probe.
 */
export interface ExpertConfig {
  name: string;
  description: string;
  persona_prompt: string;
  model: string;
  thinking: string;
  functional_role: string;
  depth: string;
  skills: string[];
  mcp_servers: string[];
  tools_allow: string[];
  step_timeout_seconds: number;
  goal_max_turns: number;
  /** Per-expert runtime isolation overrides (0 = inherit global defaults). */
  iteration_budget?: number;
  max_output_tokens?: number;
  context_window?: number;
}

export interface ExpertWithUsage extends ExpertConfig {
  team_count: number;
}

export interface ExpertWriteResult {
  experts: ExpertWithUsage[];
  error?: string;
}

export interface ExpertTransport {
  readonly kind: 'mock' | 'http';
  list(): Promise<ExpertWithUsage[]>;
  create(config: ExpertConfig, current: ExpertWithUsage[]): Promise<ExpertWriteResult>;
  update(name: string, patch: Partial<ExpertConfig>, current: ExpertWithUsage[]): Promise<ExpertWithUsage[]>;
  remove(name: string, current: ExpertWithUsage[]): Promise<ExpertWithUsage[]>;
}

export function emptyExpertConfig(): ExpertConfig {
  return {
    name: '',
    description: '',
    persona_prompt: '',
    model: 'claude-3-5-sonnet',
    thinking: 'medium',
    functional_role: 'executor',
    depth: '',
    skills: [],
    mcp_servers: [],
    tools_allow: [],
    step_timeout_seconds: 1800,
    goal_max_turns: 1,
    iteration_budget: 0,
    max_output_tokens: 0,
    context_window: 0
  };
}

export function normalizeExpert(item: Partial<ExpertWithUsage> & { name: string }): ExpertWithUsage {
  return {
    ...emptyExpertConfig(),
    ...item,
    skills: Array.isArray(item.skills) ? item.skills : [],
    mcp_servers: Array.isArray(item.mcp_servers) ? item.mcp_servers : [],
    tools_allow: Array.isArray(item.tools_allow) ? item.tools_allow : [],
    team_count: Number(item.team_count ?? 0)
  };
}

const MOCK_SEED: ExpertWithUsage[] = [
  {
    name: 'frontend-expert',
    description: 'Frontend development specialist',
    persona_prompt: 'You are a frontend expert specializing in Vue and Nuxt.',
    model: 'claude-3-5-sonnet',
    thinking: 'medium',
    functional_role: 'executor',
    depth: '',
    skills: ['code_wiki', 'text_to_image'],
    mcp_servers: [],
    tools_allow: [],
    step_timeout_seconds: 1800,
    goal_max_turns: 1,
    team_count: 2
  },
  {
    name: 'reviewer-expert',
    description: 'Code review and quality gate specialist',
    persona_prompt: 'You are a rigorous code reviewer.',
    model: 'gpt-4',
    thinking: 'high',
    functional_role: 'reviewer',
    depth: '',
    skills: ['code_wiki'],
    mcp_servers: [],
    tools_allow: [],
    step_timeout_seconds: 1200,
    goal_max_turns: 1,
    team_count: 0
  }
];

function cloneSeed(): ExpertWithUsage[] {
  return MOCK_SEED.map(item => ({ ...item, skills: [...item.skills] }));
}

export function createMockExpertTransport(): ExpertTransport {
  return {
    kind: 'mock',
    async list() {
      return cloneSeed();
    },
    async create(config, current) {
      if (current.some(item => item.name === config.name)) {
        return { experts: current, error: `专家 ${config.name} 已存在` };
      }
      return { experts: [...current, normalizeExpert({ ...config, team_count: 0 })] };
    },
    async update(name, patch, current) {
      return current.map(item => (item.name === name ? { ...item, ...patch } : item));
    },
    async remove(name, current) {
      return current.filter(item => item.name !== name);
    }
  };
}

export async function probeExpertBackend(): Promise<boolean> {
  try {
    const res = await fetchApiPayload<{ experts: unknown[] }>({ url: '/experts', method: 'get' });
    return Boolean(res && Array.isArray(res.experts));
  } catch {
    return false;
  }
}

export function createHttpExpertTransport(): ExpertTransport {
  return {
    kind: 'http',
    async list() {
      const res = await fetchApiPayload<{ experts: Array<Partial<ExpertWithUsage> & { name: string }> }>({
        url: '/experts',
        method: 'get'
      });
      return (res?.experts ?? []).map(normalizeExpert);
    },
    async create(config) {
      await fetchApiPayload({ url: '/experts', method: 'post', opts: { ...config } });
      return { experts: await this.list() };
    },
    async update(name, patch) {
      await fetchApiPayload({ url: `/experts/${encodeURIComponent(name)}`, method: 'put', opts: patch });
      return this.list();
    },
    async remove(name) {
      await fetchApiPayload({ url: `/experts/${encodeURIComponent(name)}`, method: 'delete' });
      return this.list();
    }
  };
}
