/**
 * Parameter label / hint / validation / input-sanitization helpers for the LLM
 * profile manager (extracted from `LlmModelManager.vue` as part of F4).
 * Pure presentation + validation logic over the draft form, injected with the
 * owning panel's key set and draft ref so it stays testable without mounting
 * the full manager.
 */
import { computed, type Ref } from 'vue';
import { MAX_TOKEN_GUARD_KEYS } from '@/constants/env';

/** Local-scope translation function supplied by the owning panel. */
type Translate = (key: string, named?: Record<string, unknown>) => string;

/** Sampling penalty range shared by the input attributes and the save guard. */
export const PENALTY_MIN = -2;
export const PENALTY_MAX = 2;
export const PENALTY_STEP = 0.1;

/** The 8K business floor shared by every ``*_MAX_OUTPUT_TOKEN`` field. */
export const MIN_OUTPUT_TOKENS = 8192;

/** Group name → the four-language help message key. */
export const GROUP_HELP_KEYS: Record<string, string> = {
  MAIN_LLM: 'config.llm.modelHelp.main',
  AUXILIARY_LLM: 'config.llm.modelHelp.auxiliary',
  TASKFLOW_LLM: 'config.llm.modelHelp.taskflow',
  COMPRESSION_LLM: 'config.llm.modelHelp.compression',
  SUBAGENT_LLM: 'config.llm.modelHelp.subagent',
  ITTT: 'config.llm.modelHelp.ittt',
  VTTT: 'config.llm.modelHelp.vttt',
  TTI: 'config.llm.modelHelp.tti',
  RERANKER: 'config.llm.modelHelp.reranker',
  EMBEDDING: 'config.llm.modelHelp.embedding',
  STT: 'config.llm.modelHelp.stt'
};

/** Collaborators from the owning panel (getters keep props-reactive reads live). */
export interface LlmParamSchemaDeps {
  t: Translate;
  group: () => string;
  keys: () => string[];
  draft: Ref<Record<string, string>>;
  configuredSecrets: () => Record<string, boolean> | undefined;
  selectedParams: () => Record<string, string> | undefined;
}

/**
 * Create the parameter metadata / validation / input-sanitization helpers.
 * @param deps
 */
export function useLlmParamSchema(deps: LlmParamSchemaDeps) {
  const { t, group, keys, draft, configuredSecrets, selectedParams } = deps;

  const groupHelpKey = computed(() => GROUP_HELP_KEYS[group()] ?? '');

  /**
   * Whether a parameter carries the 200K context-window floor the backend refuses
   * to start below (only MAIN_LLM / AUXILIARY_LLM are guarded).
   * @param key
   */
  const guardedTokenKey = (key: string): boolean => (MAX_TOKEN_GUARD_KEYS as readonly string[]).includes(key);

  /**
   * Whether a parameter is a per-model repetition-penalty override.
   * @param key
   */
  const isPenaltyKey = (key: string): boolean =>
    key.endsWith('_FREQUENCY_PENALTY') || key.endsWith('_PRESENCE_PENALTY');

  /**
   * Localized label for a penalty field; other parameters keep their raw env key.
   * @param key
   */
  const penaltyLabel = (key: string): string =>
    key.endsWith('_FREQUENCY_PENALTY') ? t('config.llm.frequencyPenalty') : t('config.llm.presencePenalty');

  /**
   * Localized label for one parameter field (raw env key as fallback).
   * @param key
   */
  const paramLabel = (key: string): string => {
    if (isPenaltyKey(key)) return penaltyLabel(key);
    if (key.endsWith('_MAX_OUTPUT_TOKEN')) return t('config.llm.maxOutputLabel');
    if (key.endsWith('_MAX_TOKEN')) return t('config.llm.maxContextLabel');
    if (key.endsWith('_PROVIDER')) return t('config.llm.providerLabel');
    if (key.endsWith('_API_BASE')) return t('config.llm.apiBaseLabel');
    if (key.endsWith('_API_KEY')) return t('config.llm.apiKeyLabel');
    if (key.endsWith('_ENABLE_THINKING')) return t('config.llm.enableThinkingLabel');
    if (key.endsWith('_REASONING_EFFORT')) return t('config.llm.reasoningEffortLabel');
    if (key.endsWith('_TEMPERATURE')) return t('config.llm.temperatureLabel');
    if (key.endsWith('_TOP_P')) return t('config.llm.topPLabel');
    if (key.endsWith('_MAX_RETRIES')) return t('config.llm.maxRetriesLabel');
    if (key.endsWith('_TIMEOUT')) return t('config.llm.timeoutLabel');
    // `*_API_NAME` also ends with `_NAME`: both name the provider-side model id.
    if (key.endsWith('_NAME')) return t('config.llm.nameLabel');
    return key;
  };

  /**
   * One-line explanation of a parameter field ('' when none / covered by a dedicated hint).
   * @param key
   */
  const paramHint = (key: string): string => {
    if (key.endsWith('_PROVIDER')) return t('config.llm.providerHint');
    if (key.endsWith('_API_BASE')) return t('config.llm.apiBaseHint');
    if (key.endsWith('_API_KEY')) return t('config.llm.apiKeyHint');
    if (key.endsWith('_ENABLE_THINKING')) return t('config.llm.enableThinkingHint');
    if (key.endsWith('_REASONING_EFFORT')) return t('config.llm.reasoningEffortHint');
    if (key.endsWith('_TEMPERATURE')) return t('config.llm.temperatureHint');
    if (key.endsWith('_TOP_P')) return t('config.llm.topPHint');
    if (key.endsWith('_MAX_RETRIES')) return t('config.llm.maxRetriesHint');
    if (key.endsWith('_TIMEOUT')) return t('config.llm.timeoutHint');
    if (key.endsWith('_NAME')) return t('config.llm.nameHint');
    return '';
  };

  /**
   * API keys are write-only: the backend never returns their value.
   * @param key
   */
  const isSecretKey = (key: string): boolean => key.endsWith('_API_KEY');

  /**
   * Whether a secret is already stored (backend flag or a typed profile key).
   * @param key
   */
  const secretConfigured = (key: string): boolean =>
    configuredSecrets()?.[key] === true || !!selectedParams()?.[key]?.trim();

  /**
   * Whether the draft's penalty value is non-empty and outside the valid range.
   * @param key
   */
  const isInvalidPenalty = (key: string): boolean => {
    const raw = (draft.value[key] ?? '').trim();
    if (!raw) return false;
    const value = Number(raw);
    return !Number.isFinite(value) || value < PENALTY_MIN || value > PENALTY_MAX;
  };

  /** Penalty fields currently blocking save/apply/test. */
  const invalidPenaltyKeys = computed(() => keys().filter(key => isPenaltyKey(key) && isInvalidPenalty(key)));

  /**
   * Whether a parameter is a per-family output cap.
   * @param key
   */
  const isOutputCapKey = (key: string): boolean => key.endsWith('_MAX_OUTPUT_TOKEN');

  /**
   * The draft's context window for an output-cap key, or null when empty.
   * @param key
   */
  const outputCapWindow = (key: string): number | null => {
    const windowKey = key.replace('_MAX_OUTPUT_TOKEN', '_MAX_TOKEN');
    const raw = String(draft.value[windowKey] ?? '').trim();
    if (!raw) return null;
    const value = Number(raw);
    return Number.isFinite(value) && value > 0 ? value : null;
  };

  /**
   * Whether the draft's output cap is below the 8K floor or not smaller than the window.
   * @param key
   */
  const isInvalidOutputCap = (key: string): boolean => {
    const raw = String(draft.value[key] ?? '').trim();
    if (!raw) return false;
    const value = Number(raw);
    if (!Number.isInteger(value) || value < MIN_OUTPUT_TOKENS) return true;
    const window = outputCapWindow(key);
    return window !== null && value >= window;
  };

  /**
   * Keep the output-cap draft a STRING (v-model on type=number would cast it).
   * @param key
   * @param event
   */
  const onOutputCapInput = (key: string, event: Event): void => {
    draft.value = {
      ...draft.value,
      [key]: (event.target as HTMLInputElement).value
    };
  };

  /** Output-cap fields currently blocking save/apply/test. */
  const invalidOutputCapKeys = computed(() => keys().filter(key => isOutputCapKey(key) && isInvalidOutputCap(key)));

  /**
   * Reject a non-numeric keystroke before it reaches a penalty input.
   * @param event
   */
  const onPenaltyKeydown = (event: KeyboardEvent): void => {
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    if (event.key.length > 1) return;
    if (!/^[0-9.-]$/.test(event.key)) event.preventDefault();
  };

  /**
   * Accept only digits / one dot / a leading minus, clamping out-of-range values.
   * @param key
   * @param event
   */
  const onPenaltyInput = (key: string, event: Event): void => {
    const input = event.target as HTMLInputElement;
    const raw = input.value;
    if (raw === '' || raw === '-') {
      draft.value[key] = raw;
      return;
    }
    const value = Number(raw);
    if (!Number.isFinite(value)) {
      draft.value[key] = '';
      input.value = '';
      return;
    }
    if (value < PENALTY_MIN || value > PENALTY_MAX) {
      const clamped = Math.min(PENALTY_MAX, Math.max(PENALTY_MIN, value));
      const text = String(Number(clamped.toFixed(2)));
      draft.value[key] = text;
      input.value = text;
      return;
    }
    draft.value[key] = raw;
  };

  /**
   * Clamp a penalty to the allowed range (and two decimals) on blur/change.
   * @param key
   */
  const clampPenalty = (key: string): void => {
    const raw = (draft.value[key] ?? '').trim();
    if (!raw || raw === '-' || raw === '.') {
      draft.value[key] = '';
      return;
    }
    const value = Number(raw);
    if (!Number.isFinite(value)) {
      draft.value[key] = '';
      return;
    }
    const clamped = Math.min(PENALTY_MAX, Math.max(PENALTY_MIN, value));
    draft.value[key] = String(Number(clamped.toFixed(2)));
  };

  return {
    groupHelpKey,
    guardedTokenKey,
    isPenaltyKey,
    penaltyLabel,
    paramLabel,
    paramHint,
    isSecretKey,
    secretConfigured,
    isInvalidPenalty,
    invalidPenaltyKeys,
    isOutputCapKey,
    outputCapWindow,
    isInvalidOutputCap,
    onOutputCapInput,
    invalidOutputCapKeys,
    onPenaltyKeydown,
    onPenaltyInput,
    clampPenalty
  };
}
