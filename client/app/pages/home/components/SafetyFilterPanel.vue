<template>
  <!-- System Config → Live Safety. Everything here applies LIVE (the backend reads
       sherry.jsonc through an mtime cache), so the switches need no restart. -->
  <div class="flex flex-col gap-4 min-w-[280px]">
    <p
      v-if="error"
      class="m-0 text-sm text-red-600 dark:text-red-400">
      {{ error }}
    </p>

    <!-- Master switch -->
    <section class="flex flex-col gap-2 rounded-lg border border-gray-100 dark:border-gray-800 p-3">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <span class="text-sm font-semibold text-gray-700 dark:text-gray-200">
          {{ t('safetyFilter.master') }}
        </span>
        <ToggleSwitch
          :model-value="enabled"
          data-test="safety-master-switch"
          :aria-label="t('safetyFilter.master')"
          @update:model-value="onMasterChange" />
      </div>
      <small class="text-xs text-gray-400 dark:text-gray-500">{{ t('safetyFilter.masterHint') }}</small>
    </section>

    <!-- LLM moderation. The switch is unavailable until a review model is set:
         the backend ALSO refuses to run the review without one. -->
    <section class="flex flex-col gap-2 rounded-lg border border-gray-100 dark:border-gray-800 p-3">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <span class="text-sm font-semibold text-gray-700 dark:text-gray-200">
          {{ t('safetyFilter.llm') }}
        </span>
        <ToggleSwitch
          :model-value="llmOn"
          data-test="safety-llm-switch"
          :disabled="!llmModel.trim()"
          :aria-label="t('safetyFilter.llm')"
          @update:model-value="onLlmSwitchChange" />
      </div>
      <small class="text-xs text-gray-400 dark:text-gray-500">
        {{ llmModel.trim() ? t('safetyFilter.llmHint') : t('safetyFilter.llmModelRequired') }}
      </small>
      <label class="text-xs text-gray-500 dark:text-gray-400">{{ t('safetyFilter.llmModel') }}</label>
      <InputText
        v-model="llmModel"
        class="w-full font-mono text-xs"
        data-test="safety-llm-model"
        :placeholder="t('safetyFilter.llmModelPlaceholder')"
        autocomplete="off"
        spellcheck="false"
        @change="saveSwitches" />
      <label class="text-xs text-gray-500 dark:text-gray-400">{{ t('safetyFilter.llmMode') }}</label>
      <Select
        :model-value="llmMode"
        :options="modeOptions"
        option-label="label"
        option-value="value"
        class="w-full text-xs"
        data-test="safety-llm-mode"
        :disabled="!llmOn"
        @update:model-value="onModeChange" />
    </section>

    <!-- Keyword rules: the file is operator-owned; the editor writes it whole. -->
    <section class="flex flex-col gap-2 rounded-lg border border-gray-100 dark:border-gray-800 p-3">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <span class="text-sm font-semibold text-gray-700 dark:text-gray-200">
          {{ t('safetyFilter.rules') }}
        </span>
        <span class="text-xs text-gray-500 dark:text-gray-400">
          {{ t('safetyFilter.rulesCount', { count: rulesCount }) }}
        </span>
      </div>
      <small class="text-xs text-gray-400 dark:text-gray-500">{{ t('safetyFilter.rulesHint') }}</small>
      <small class="font-mono text-[0.7rem] text-gray-400 dark:text-gray-500">{{ rulesPath }}</small>
      <Textarea
        v-model="rulesText"
        class="w-full font-mono text-xs"
        rows="10"
        auto-resize
        data-test="safety-rules-editor"
        :aria-label="t('safetyFilter.rules')" />
      <div class="flex flex-wrap items-center gap-2">
        <Button
          :label="t('safetyFilter.saveRules')"
          icon="pi pi-check"
          size="small"
          :loading="saving"
          data-test="safety-rules-save"
          v-debounce:click.500="saveRules" />
        <span class="text-xs text-gray-400 dark:text-gray-500">{{ t('safetyFilter.rulesFormat') }}</span>
      </div>
    </section>

    <!-- Test one piece of text against the loaded rules. -->
    <section class="flex flex-col gap-2 rounded-lg border border-gray-100 dark:border-gray-800 p-3">
      <span class="text-sm font-semibold text-gray-700 dark:text-gray-200">
        {{ t('safetyFilter.test') }}
      </span>
      <div class="flex flex-wrap items-center gap-2">
        <InputText
          v-model="testText"
          class="flex-1 min-w-40 text-xs"
          data-test="safety-test-input"
          :placeholder="t('safetyFilter.testPlaceholder')"
          autocomplete="off"
          spellcheck="false" />
        <Button
          :label="t('safetyFilter.testRun')"
          icon="pi pi-search"
          size="small"
          text
          data-test="safety-test-run"
          :loading="testing"
          :disabled="!testText.trim()"
          v-debounce:click.500="runTest" />
      </div>
      <ul
        v-if="testHits.length"
        class="m-0 flex list-none flex-col gap-1 p-0"
        data-test="safety-test-hits">
        <li
          v-for="(hit, index) in testHits"
          :key="index"
          class="flex items-center gap-2 rounded px-1 py-1 text-xs">
          <span class="shrink-0 rounded bg-red-500/15 px-1.5 py-0.5 text-[0.65rem] text-red-500">{{ hit.action }}</span>
          <span class="min-w-0 flex-1 truncate font-mono">{{ hit.pattern }}</span>
          <span class="shrink-0 truncate text-gray-400 dark:text-gray-500">{{ hit.matched_text }}</span>
        </li>
      </ul>
      <small
        v-else-if="tested"
        class="text-xs text-gray-400 dark:text-gray-500"
        data-test="safety-test-empty">
        {{ t('safetyFilter.testEmpty') }}
      </small>
    </section>

    <!-- Recent filter events (process-level ring; not persisted). -->
    <section class="flex flex-col gap-2 rounded-lg border border-gray-100 dark:border-gray-800 p-3">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <span class="text-sm font-semibold text-gray-700 dark:text-gray-200">
          {{ t('safetyFilter.log') }}
        </span>
        <Button
          icon="pi pi-refresh"
          size="small"
          text
          severity="secondary"
          :aria-label="t('safetyFilter.refresh')"
          data-test="safety-log-refresh"
          :loading="logLoading"
          v-debounce:click.500="loadLog" />
      </div>
      <ul
        v-if="logEvents.length"
        class="m-0 flex max-h-48 list-none flex-col gap-1 overflow-y-auto p-0"
        data-test="safety-log-list">
        <li
          v-for="(event, index) in logEvents"
          :key="index"
          class="flex items-center gap-2 rounded px-1 py-1 text-xs text-gray-600 dark:text-gray-300">
          <span class="shrink-0 font-mono text-[0.65rem] text-gray-400 dark:text-gray-500">{{
            formatTime(event.at)
          }}</span>
          <span class="shrink-0 rounded bg-gray-500/15 px-1.5 py-0.5 text-[0.65rem]">{{ event.layer }}</span>
          <span class="min-w-0 flex-1 truncate">{{ event.message }}</span>
        </li>
      </ul>
      <small
        v-else
        class="text-xs text-gray-400 dark:text-gray-500">
        {{ t('safetyFilter.logEmpty') }}
      </small>
    </section>
  </div>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import messages from '@/i18n/locales/components/SafetyFilterPanel.json';

import type { SafetyLogEvent, SafetyRule, SafetyTestHit } from '~/composables/safetyFilter';

/**
 * The live-stream safety tab (System Config → Live Safety).
 *
 * Two halves with different storage: the switches are `sherry.jsonc` keys (saved
 * through the App Config writer, read live by the backend), the keyword RULES are
 * the operator's own file (its own endpoint, validated there). The LLM switch is
 * disabled until a review model is typed — the backend independently refuses to
 * run a review without one.
 */
const { t } = useI18n({ useScope: 'local', messages });

const MODE_KEYWORDS = 'on_keyword_hit';
const MODE_ALWAYS = 'always';

const enabled = ref(false);
const llmOn = ref(false);
const llmMode = ref<string>(MODE_KEYWORDS);
const llmModel = ref('');

const rulesText = ref('{\n  "rules": []\n}');
const rulesCount = ref(0);
const rulesPath = ref('');
const saving = ref(false);

const testText = ref('');
const testHits = ref<SafetyTestHit[]>([]);
const tested = ref(false);
/** A rule-test request is in flight (spinner lock; the debounce eats fast double clicks). */
const testing = ref(false);

const logEvents = ref<SafetyLogEvent[]>([]);
/** A log read is in flight. */
const logLoading = ref(false);
const error = ref('');

/** The LLM review strategy options (the SELECT the switch reveals). */
const modeOptions = [
  { label: t('safetyFilter.modeKeywordHit'), value: MODE_KEYWORDS },
  { label: t('safetyFilter.modeAlways'), value: MODE_ALWAYS }
];

/**
 * Format one event timestamp as a local time-of-day.
 * @param at
 */
const formatTime = (at: number): string => new Date(at * 1000).toLocaleTimeString();

/**
 * Master switch: apply the new value first, then persist.
 * @param value
 */
const onMasterChange = (value: unknown): void => {
  enabled.value = Boolean(value);
  void saveSwitches();
};

/**
 * LLM switch: off writes the `off` mode; on restores the chosen strategy.
 * @param value
 */
const onLlmSwitchChange = (value: unknown): void => {
  llmOn.value = Boolean(value);
  void saveSwitches();
};

/**
 * Strategy select (only meaningful while the LLM switch is on).
 * @param value
 */
const onModeChange = (value: unknown): void => {
  llmMode.value = String(value);
  void saveSwitches();
};

/** Persist the three switches/mode/model; the backend applies them live. */
const saveSwitches = async (): Promise<void> => {
  error.value = '';
  try {
    await writeSherryConfig({
      'safety_filter.enabled': enabled.value ? 'true' : 'false',
      'safety_filter.llm_moderation_mode': llmOn.value ? llmMode.value : 'off',
      'safety_filter.llm_moderation_model': llmModel.value.trim()
    });
  } catch {
    error.value = t('safetyFilter.saveError');
  }
};

/** Load the switches from the App Config registry. */
const loadSettings = async (): Promise<void> => {
  try {
    const payload = await readSherryConfig();
    const byKey = new Map((payload.entries || []).map(entry => [entry.key, entry.value]));
    enabled.value = String(byKey.get('safety_filter.enabled') ?? 'false').toLowerCase() === 'true';
    const mode = String(byKey.get('safety_filter.llm_moderation_mode') ?? 'off');
    llmOn.value = mode !== 'off';
    llmMode.value = mode === MODE_ALWAYS ? MODE_ALWAYS : MODE_KEYWORDS;
    llmModel.value = String(byKey.get('safety_filter.llm_moderation_model') ?? '');
  } catch {
    error.value = t('safetyFilter.loadError');
  }
};

/** Load the rules file into the editor. */
const loadRules = async (): Promise<void> => {
  try {
    const snapshot = await readSafetyRules();
    rulesCount.value = snapshot.count;
    rulesPath.value = snapshot.path;
    rulesText.value = JSON.stringify(
      {
        rules: snapshot.rules.map((rule: SafetyRule) => ({
          pattern: rule.pattern,
          type: rule.type,
          action: rule.action,
          scope: rule.scope,
          replacement: rule.replacement
        }))
      },
      null,
      2
    );
  } catch {
    error.value = t('safetyFilter.loadError');
  }
};

/** Validate + write the edited rules. */
const saveRules = async (): Promise<void> => {
  error.value = '';
  let parsed: unknown;
  try {
    parsed = JSON.parse(rulesText.value);
  } catch {
    error.value = t('safetyFilter.rulesJsonInvalid');
    return;
  }
  const rules = (parsed as { rules?: SafetyRule[] })?.rules;
  if (!Array.isArray(rules)) {
    error.value = t('safetyFilter.rulesJsonInvalid');
    return;
  }
  saving.value = true;
  try {
    const result = await writeSafetyRules(rules);
    if (!result.success) {
      error.value = result.message || t('safetyFilter.rulesWriteFailed');
      return;
    }
    await loadRules();
    toastSuccess(t('safetyFilter.rulesSaved'));
  } catch {
    error.value = t('safetyFilter.rulesWriteFailed');
  } finally {
    saving.value = false;
  }
};

/** Scan the sample text (output scope) against the loaded rules. */
const runTest = async (): Promise<void> => {
  tested.value = false;
  testing.value = true;
  try {
    testHits.value = await testSafetyRules(testText.value, 'output');
    tested.value = true;
  } catch {
    error.value = t('safetyFilter.loadError');
  } finally {
    testing.value = false;
  }
};

/** Pull the recent filter events. */
async function loadLog(): Promise<void> {
  logLoading.value = true;
  try {
    logEvents.value = await readSafetyLog(undefined, 50);
  } catch {
    error.value = t('safetyFilter.loadError');
  } finally {
    logLoading.value = false;
  }
}

onMounted(() => {
  void loadSettings();
  void loadRules();
  void loadLog();
});
</script>
