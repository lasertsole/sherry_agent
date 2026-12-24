/**
 * Shared agent scope options and labels.
 *
 * The four `scope_*` translations live once in `app/i18n/locales/*.json`
 * (`config.agent.models.scope_*`, `config.agent.skills.scope_*`). Panels that
 * let the user pick a model or skill scope must import these constants and
 * labels instead of copy-pasting the options or the localized strings.
 *
 * @module composables/use-scope-labels
 */
import { computed, type ComputedRef } from 'vue';
import { useI18n } from 'vue-i18n';

export const AGENT_MODEL_SCOPES = ['main', 'subagent'] as const;
export type AgentModelScope = (typeof AGENT_MODEL_SCOPES)[number];

export const AGENT_SKILL_SCOPES = ['builtin', 'thirdparty'] as const;
export type AgentSkillScope = (typeof AGENT_SKILL_SCOPES)[number];

/** Locale-reactive labels for the model/skill scope pickers. */
export interface ScopeLabels {
  modelLabels: ComputedRef<Record<AgentModelScope, string>>;
  skillLabels: ComputedRef<Record<AgentSkillScope, string>>;
}

export function useScopeLabels(): ScopeLabels {
  const { t } = useI18n({ useScope: 'global' });
  const modelLabels = computed<Record<AgentModelScope, string>>(() => ({
    main: t('config.agent.models.scope_main'),
    subagent: t('config.agent.models.scope_subagent')
  }));
  const skillLabels = computed<Record<AgentSkillScope, string>>(() => ({
    builtin: t('config.agent.skills.scope_builtin'),
    thirdparty: t('config.agent.skills.scope_thirdparty')
  }));
  return { modelLabels, skillLabels };
}
