/**
 * Expert registry store (UI upgrade S2 → expert-team mode).
 *
 * The `/experts` backend landed with the expert-team plan. The store keeps a
 * deterministic in-memory mock as its DEFAULT and as a fail-open fallback (a
 * packaged client with no reachable backend must still render a usable library),
 * and exposes `useBackend()` to switch to the live CRUD surface. The expert
 * panel calls `useBackend()` on mount: a successful probe flips the store to
 * the real registry; a failure keeps the mock. CRUD shape is identical either
 * way, so callers never branch on transport.
 */
import { defineStore } from 'pinia';
import { computed, ref } from 'vue';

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
}

export interface ExpertWithUsage extends ExpertConfig {
  team_count: number;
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

const emptyConfig = (): ExpertConfig => ({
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
  goal_max_turns: 1
});

export const useExpertRegistryStore = defineStore('expert-registry', () => {
  const experts = ref<ExpertWithUsage[]>([]);
  const loading = ref(false);
  const error = ref<string | null>(null);
  /** Mock is the shipped default; a successful backend probe flips it off. */
  const useMock = ref(true);

  const byName = computed(() => new Map(experts.value.map(expert => [expert.name, expert])));

  /**
   * Normalize a backend row so older/missing fields never break the UI.
   * @param item The raw backend row (name required).
   * @returns A complete ExpertWithUsage with all fields present.
   */
  function normalize(item: Partial<ExpertWithUsage> & { name: string }): ExpertWithUsage {
    return {
      ...emptyConfig(),
      ...item,
      skills: Array.isArray(item.skills) ? item.skills : [],
      mcp_servers: Array.isArray(item.mcp_servers) ? item.mcp_servers : [],
      tools_allow: Array.isArray(item.tools_allow) ? item.tools_allow : [],
      team_count: Number(item.team_count ?? 0)
    };
  }

  async function loadAll(): Promise<void> {
    loading.value = true;
    error.value = null;
    try {
      if (useMock.value) {
        experts.value = MOCK_SEED.map(item => ({ ...item, skills: [...item.skills] }));
        return;
      }
      const res = await fetchApiPayload<{ experts: Array<Partial<ExpertWithUsage> & { name: string }> }>({
        url: '/experts',
        method: 'get'
      });
      experts.value = (res?.experts ?? []).map(normalize);
    } catch (err) {
      error.value = String(err);
      // Fail-open: a backend that disappears must not break the UI. Flip the
      // mode back too — otherwise later CRUD calls still hit the dead backend
      // while the screen shows the fallback library.
      useMock.value = true;
      experts.value = MOCK_SEED.map(item => ({ ...item, skills: [...item.skills] }));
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
    try {
      const res = await fetchApiPayload<{ experts: unknown[] }>({ url: '/experts', method: 'get' });
      if (!res || !Array.isArray(res.experts)) return false;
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

  async function create(config: ExpertConfig): Promise<void> {
    if (!useMock.value) {
      await write(async () => {
        await fetchApiPayload({ url: '/experts', method: 'post', opts: { ...config } });
        await loadAll();
      });
    } else if (byName.value.has(config.name)) {
      error.value = `专家 ${config.name} 已存在`;
    } else {
      experts.value = [...experts.value, normalize({ ...config, team_count: 0 })];
    }
  }

  async function update(name: string, patch: Partial<ExpertConfig>): Promise<void> {
    if (!useMock.value) {
      await write(async () => {
        await fetchApiPayload({ url: `/experts/${encodeURIComponent(name)}`, method: 'put', opts: patch });
        await loadAll();
      });
    } else {
      experts.value = experts.value.map(item => (item.name === name ? { ...item, ...patch } : item));
    }
  }

  async function remove(name: string): Promise<void> {
    if (!useMock.value) {
      await write(async () => {
        await fetchApiPayload({ url: `/experts/${encodeURIComponent(name)}`, method: 'delete' });
        await loadAll();
      });
    } else {
      experts.value = experts.value.filter(item => item.name !== name);
    }
  }

  /**
   * Blank form model for the create flow.
   * @returns A fresh empty ExpertConfig.
   */
  function newConfig(): ExpertConfig {
    return emptyConfig();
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
