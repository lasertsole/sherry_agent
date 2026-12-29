/**
 * Agent models / Skills draft state for the persona panel (extracted from
 * `PersonaPanel.vue` as part of F1). The catalogue comes from the backend once;
 * the drafts below are what Save Preset stores and Apply writes to the session.
 *
 * Store helpers stay auto-imported so Vitest's `vi.stubGlobal` injection keeps
 * working; the translation function is passed in from the panel's local i18n
 * scope.
 */
import { computed, ref } from 'vue';
import type { AgentConfig } from '@/composables/db';
import type { SessionModelProfile } from '~/composables/bridge/session';
import { FOLLOW_TIER_ID } from '~/stores/agent-config';
import { ENV_MODEL_ID } from '~/stores/session-model';

/** Local-scope translation function supplied by the owning panel. */
type Translate = (key: string, named?: Record<string, unknown>) => string;

/** The 8K business floor for a role profile's output cap. */
const MIN_ROLE_MAX_OUTPUT_TOKENS = 8192;

/**
 * Create the agent models / skills draft state machine.
 * @param t Translation function from the panel's local i18n scope.
 * @returns The agent models / skills draft bindings.
 */
export function usePersonaAgentDraft(t: Translate) {
  const agentStore = useAgentConfigStore();
  const llmProfiles = useLlmProfilesStore();

  /** role → chosen env-config profile id (`''` = follow the role tier). */
  const agentRoleModels = ref<Record<string, string>>({});
  /** role → the role profile's own output cap (decimal string, min 8192). */
  const agentRoleMaxOutputs = ref<Record<string, string>>({});
  /** Skill names whose index entries enter the prompt (`null` = every skill). */
  const agentSkills = ref<string[] | null>(null);
  /** Main-agent model for this preset (`ENV_MODEL_ID` = follow the env config). */
  const agentMainModel = ref<string>(ENV_MODEL_ID);

  /** Select-options: "follow the role tier" + every env-config profile. */
  const agentRoleModelOptions = computed<Array<{ label: string; value: string }>>(() => [
    { label: t('config.agent.subagents.followTier'), value: FOLLOW_TIER_ID },
    ...llmProfiles.listFor('MAIN_LLM').map(profile => ({ label: profile.label, value: profile.id }))
  ]);

  /** Select-options: "follow the environment config" + every env-config profile. */
  const agentMainModelOptions = computed<Array<{ label: string; value: string }>>(() => [
    { label: t('config.agent.models.followEnv'), value: ENV_MODEL_ID },
    ...llmProfiles.listFor('MAIN_LLM').map(profile => ({ label: profile.label, value: profile.id }))
  ]);

  /** The profile id the Main agent picker shows (an unknown id falls back to env). */
  const agentMainModelId = computed<string>(() =>
    llmProfiles.byId('MAIN_LLM', agentMainModel.value) ? agentMainModel.value : ENV_MODEL_ID
  );

  /**
   * The skill's profile descriptor for the main-model payload (null = env).
   * @returns The chosen profile, or null to follow the environment config.
   */
  const agentMainModelProfile = (): SessionModelProfile | null => {
    const profile = llmProfiles.byId('MAIN_LLM', agentMainModelId.value);
    return profile ? llmProfiles.toSessionProfile(profile) : null;
  };

  /**
   * The hover text of one skill row: the SKILL.md description, the frontmatter's
   * trigger / exclusion conditions when present, plus the locked explanation for a
   * required skill.
   * @param skill Catalogue skill entry.
   * @param skill.name Skill name.
   * @param skill.description SKILL.md description.
   * @param skill.when_to_use Frontmatter trigger condition.
   * @param skill.when_not_to_use Frontmatter exclusion condition.
   * @param skill.required Whether the skill is locked into the required chain.
   * @returns The hover text for one skill row.
   */
  const skillTooltip = (skill: {
    name: string;
    description?: string;
    when_to_use?: string;
    when_not_to_use?: string;
    required?: boolean;
  }): string => {
    const parts = [skill.description || skill.name];
    if (skill.when_to_use) parts.push(`${t('config.agent.skills.whenToUse')}: ${skill.when_to_use}`);
    if (skill.when_not_to_use) parts.push(`${t('config.agent.skills.whenNotToUse')}: ${skill.when_not_to_use}`);
    if (skill.required === true) parts.push(t('config.agent.skills.requiredHint'));
    return parts.join('\n');
  };

  /** Which Agent models sub-tab is on screen. */
  const modelScope = ref<(typeof AGENT_MODEL_SCOPES)[number]>('main');

  /** Which Skills sub-tab is on screen. */
  const skillsScope = ref<(typeof AGENT_SKILL_SCOPES)[number]>('builtin');

  /** The skills of the active sub-tab. */
  const agentVisibleSkills = computed(() =>
    skillsScope.value === 'builtin' ? agentStore.skills.builtin : agentStore.skills.thirdParty
  );

  /** Skill names the draft keeps (required always in; every skill with no opinion). */
  const agentEnabledSkills = computed<string[]>(() => {
    const all = agentStore.catalog.skills;
    if (agentSkills.value === null) return all.map(skill => skill.name);
    const selected = new Set(agentSkills.value);
    return all.filter(skill => selected.has(skill.name) || skill.required === true).map(skill => skill.name);
  });

  /**
   * Whether one skill is checked.
   * @param name Skill name.
   * @returns True when the skill is in the draft's enabled list.
   */
  const agentSkillSelected = (name: string): boolean => agentEnabledSkills.value.includes(name);

  /**
   * Toggle one skill's index entry (the draft starts as "no opinion" = all on).
   * @param name Skill name.
   */
  const toggleSkill = (name: string): void => {
    if (agentStore.catalog.skills.some(skill => skill.name === name && skill.required === true)) return;
    const current = agentEnabledSkills.value;
    agentSkills.value = current.includes(name) ? current.filter(candidate => candidate !== name) : [...current, name];
  };

  /** Keep every skill in the index (the draft collapses back to "no opinion"). */
  const selectAllSkills = (): void => {
    agentSkills.value = null;
  };

  /** Drop every skill's index entry (an explicit, legal empty selection). */
  const clearAllSkills = (): void => {
    agentSkills.value = [];
  };

  /**
   * The profile id a role's picker shows (`''` = follow the tier).
   * @param role Functional role.
   * @returns The draft profile id, or the follow-tier sentinel.
   */
  const agentRoleModelId = (role: string): string => agentRoleModels.value[role] || FOLLOW_TIER_ID;

  /**
   * A role's output cap, defaulting to the 8K floor when the draft is empty.
   * @param role Functional role.
   * @returns The role's output cap in tokens.
   */
  const agentRoleMaxOutput = (role: string): number => {
    const parsed = Number(agentRoleMaxOutputs.value[role]);
    return Number.isFinite(parsed) && parsed >= MIN_ROLE_MAX_OUTPUT_TOKENS ? parsed : MIN_ROLE_MAX_OUTPUT_TOKENS;
  };

  /**
   * Point one role at an env-config profile (or back at its tier). Selecting a
   * profile seeds the output cap from that profile (default 8192).
   * @param role Functional role.
   * @param profileId Chosen profile id (`''` = follow the tier).
   */
  const setRoleModel = (role: string, profileId: string): void => {
    const chosen = String(profileId ?? '');
    const profile = chosen && chosen !== FOLLOW_TIER_ID ? llmProfiles.byId('MAIN_LLM', chosen) : undefined;
    agentRoleModels.value = {
      ...agentRoleModels.value,
      [role]: chosen === FOLLOW_TIER_ID ? '' : chosen
    };
    agentRoleMaxOutputs.value = {
      ...agentRoleMaxOutputs.value,
      [role]: profile
        ? (llmProfiles.toSubagentProfile(profile).max_output_tokens ?? String(MIN_ROLE_MAX_OUTPUT_TOKENS))
        : ''
    };
  };

  /**
   * Update a role's output cap in the draft, clamped to the 8K floor.
   * @param role Functional role.
   * @param event Change event from the numeric input.
   */
  const setRoleModelMaxOutput = (role: string, event: Event): void => {
    const parsed = Number((event.target as HTMLInputElement).value);
    const next = Number.isFinite(parsed)
      ? Math.max(MIN_ROLE_MAX_OUTPUT_TOKENS, Math.trunc(parsed))
      : MIN_ROLE_MAX_OUTPUT_TOKENS;
    agentRoleMaxOutputs.value = {
      ...agentRoleMaxOutputs.value,
      [role]: String(next)
    };
  };

  /**
   * Build the payload from the drafts.
   * @returns The `agent` block ({} when everything is at its default).
   */
  const buildAgentDraft = (): AgentConfig => {
    const models: Record<string, SessionModelProfile | null> = {};
    for (const role of agentStore.subagentRoles) {
      const profileId = agentRoleModels.value[role.role] ?? '';
      if (!profileId) {
        models[role.role] = null;
        continue;
      }
      const profile = llmProfiles.byId('MAIN_LLM', profileId);
      const base = profile ? llmProfiles.toSubagentProfile(profile) : null;
      models[role.role] = base ? { ...base, max_output_tokens: String(agentRoleMaxOutput(role.role)) } : null;
    }
    const anyModel = Object.values(models).some(value => value !== null);
    const block: AgentConfig = {};
    if (anyModel) block.subagent_models = models;
    // `null` = no opinion (every skill stays in the index) and collapses away; an
    // explicit list — including the empty "only the required chain" choice — is
    // stored as-is.
    if (agentSkills.value !== null) block.skills = [...agentSkills.value];
    return block;
  };

  /**
   * Load an `agent` block into the drafts (a preset selection, a session hydrate).
   * @param block Stored / effective config ({} = every default).
   */
  const fillAgentDraft = (block: AgentConfig | undefined): void => {
    const models: Record<string, string> = {};
    const outputs: Record<string, string> = {};
    for (const [role, profile] of Object.entries(block?.subagent_models ?? {})) {
      models[role] = profile?.id ?? '';
      outputs[role] = profile?.max_output_tokens ?? String(MIN_ROLE_MAX_OUTPUT_TOKENS);
    }
    agentRoleModels.value = models;
    agentRoleMaxOutputs.value = outputs;
    agentSkills.value = Array.isArray(block?.skills) ? [...block.skills] : null;
  };

  return {
    agentRoleModels,
    agentRoleMaxOutputs,
    agentSkills,
    agentMainModel,
    agentRoleModelOptions,
    agentMainModelOptions,
    agentMainModelId,
    agentMainModelProfile,
    skillTooltip,
    modelScope,
    skillsScope,
    agentVisibleSkills,
    agentEnabledSkills,
    agentSkillSelected,
    toggleSkill,
    selectAllSkills,
    clearAllSkills,
    agentRoleModelId,
    agentRoleMaxOutput,
    setRoleModel,
    setRoleModelMaxOutput,
    buildAgentDraft,
    fillAgentDraft
  };
}
