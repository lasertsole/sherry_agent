<template>
  <div
    class="flex flex-col gap-3 rounded-lg border border-gray-100 p-3 dark:border-gray-800"
    :data-test="`model-profile-${group}`">
    <!-- Group header: the chevron + title toggle the panel; the help mark is a
         SEPARATE button beside it (a button inside a button is invalid HTML). -->
    <div class="flex w-full items-center gap-1.5">
      <button
        type="button"
        class="flex min-w-0 flex-1 cursor-pointer items-center gap-2 text-left"
        :aria-expanded="!collapsed"
        :aria-label="collapsed ? t('config.llm.expand') : t('config.llm.collapse')"
        @click="collapsed = !collapsed">
        <i
          :class="['pi text-xs text-gray-400 dark:text-gray-500', collapsed ? 'pi-chevron-right' : 'pi-chevron-down']"
          aria-hidden="true"></i>
        <span class="truncate text-xs font-semibold text-gray-500 dark:text-gray-400">{{ groupTitle }}</span>
      </button>
      <button
        v-if="groupHelpKey"
        type="button"
        class="flex h-4 w-4 shrink-0 cursor-pointer items-center justify-center rounded-full border border-solid border-gray-300 !p-0 text-[10px] leading-none text-gray-400 dark:text-gray-500 transition-colors hover:border-theme-main hover:text-theme-main dark:border-gray-600"
        data-test="model-group-help"
        :aria-label="t('config.llm.groupHelpLabel', { group: groupTitle })"
        :aria-expanded="helpOpen"
        @click.stop="helpOpen = !helpOpen">
        ?
      </button>
    </div>
    <p
      v-if="helpOpen && groupHelpKey"
      class="m-0 whitespace-pre-line rounded bg-sky-50 px-2 py-1 text-[11px] leading-relaxed text-sky-700 dark:bg-sky-900/30 dark:text-sky-300"
      data-test="model-group-help-text">
      {{ t(groupHelpKey) }}
    </p>

    <div
      v-if="!collapsed"
      class="grid gap-4 md:grid-cols-[minmax(140px,240px)_minmax(200px,1fr)] min-w-[480px]">
      <!-- Left column: model list + add button -->
      <div class="flex flex-col gap-2">
        <!-- Saved-model budget: only the stored (non-local) entries count against
             the cap, so the counter sits next to the button it disables. -->
        <div class="flex items-center gap-2">
          <Button
            :label="t('config.llm.add')"
            icon="pi pi-plus"
            size="small"
            severity="secondary"
            outlined
            class="flex-1"
            :disabled="atCapacity"
            :title="atCapacity ? t('config.llm.maxModels', { max: MAX_PROFILES_PER_GROUP }) : ''"
            @click="addModel" />
          <span
            class="shrink-0 font-mono text-xs"
            :class="atCapacity ? 'text-amber-600 dark:text-amber-400' : 'text-gray-500 dark:text-gray-400'">
            {{ t('config.llm.count', { n: profiles.length, max: MAX_PROFILES_PER_GROUP }) }}
          </span>
        </div>

        <p
          v-if="profiles.length === 0"
          class="m-0 text-xs text-gray-400 dark:text-gray-500">
          {{ t('config.llm.empty') }}
        </p>

        <!-- Built-in local entry stays PINNED above the scroll area; the saved
             profiles below scroll once they outgrow the box. -->
        <LlmProfileRow
          v-if="localEntry"
          :entry="localEntry"
          :selected="localEntry.id === selectedId"
          :active="isActive(localEntry)"
          @select="selectModel(localEntry.id)" />
        <div class="flex max-h-56 flex-col gap-2 overflow-y-auto">
          <LlmProfileRow
            v-for="row in profileRows"
            :key="row.id"
            :entry="row"
            :selected="row.id === selectedId"
            :active="isActive(row)"
            @select="selectModel(row.id)" />
        </div>
      </div>

      <!-- Right column: parameters of the selected model + save/apply -->
      <div
        v-if="selected"
        class="flex flex-col gap-2">
        <!-- Optional internal families: say what the card serves and that an
             empty Provider + API Base means "follow the auxiliary model". -->
        <p
          v-if="props.group === 'COMPRESSION_LLM' && !isLocalEntrySelected"
          class="m-0 rounded bg-sky-50 px-2 py-1 text-[11px] text-sky-700 dark:bg-sky-900/30 dark:text-sky-300">
          {{ t('config.llm.compressionScope') }}
        </p>
        <p
          v-if="isInternalFamily && followsAuxiliary && !isLocalEntrySelected"
          class="m-0 rounded bg-amber-50 px-2 py-1 text-[11px] text-amber-700 dark:bg-amber-900/30 dark:text-amber-300"
          data-test="follows-auxiliary">
          {{ t('config.llm.followsAuxiliary') }}
        </p>
        <!-- Per-role families: empty keeps the role's own model tier, and the
             backend reports the effective model + where it came from. -->
        <p
          v-if="isRoleFamily && followsRoleDefault && !isLocalEntrySelected"
          class="m-0 rounded bg-amber-50 px-2 py-1 text-[11px] text-amber-700 dark:bg-amber-900/30 dark:text-amber-300"
          data-test="follows-role-default">
          {{ t('config.llm.followsRoleDefault') }}
        </p>
        <p
          v-if="isRoleFamily && roleModel && !isLocalEntrySelected"
          class="m-0 rounded bg-gray-50 px-2 py-1 text-[11px] text-gray-600 dark:bg-gray-800/60 dark:text-gray-300"
          data-test="role-effective-model">
          {{ roleEffectiveText }}
        </p>
        <div
          v-for="key in paramKeys"
          :key="key"
          class="flex flex-col gap-1">
          <span
            class="text-xs text-gray-500 dark:text-gray-400"
            :title="key"
            >{{ paramLabel(key) }}</span
          >
          <!-- 200K floor, shown on the input it constrains instead of once at the
               top of the tab; hidden for the built-in local entry, whose budget the
               backend never reads. -->
          <p
            v-if="guardedTokenKey(key) && !isLocalEntrySelected"
            class="m-0 text-xs text-amber-600 dark:text-amber-400">
            {{ t('config.env.maxTokenHint') }}
          </p>
          <p
            v-if="isPenaltyKey(key) && !isLocalEntrySelected"
            class="m-0 text-xs text-gray-400 dark:text-gray-500">
            {{ t('config.llm.penaltyHint', { min: PENALTY_MIN, max: PENALTY_MAX }) }}
          </p>
          <p
            v-if="isOutputCapKey(key) && !isLocalEntrySelected"
            class="m-0 text-xs text-gray-400 dark:text-gray-500">
            {{ t('config.llm.maxOutputHint', { min: MIN_OUTPUT_TOKENS }) }}
          </p>
          <!-- One-line explanation of the remaining env fields: the raw key
               alone did not say what the setting does. -->
          <p
            v-if="paramHint(key) && !isLocalEntrySelected"
            class="m-0 text-xs text-gray-400 dark:text-gray-500">
            {{ paramHint(key) }}
          </p>
          <!-- Penalty keys use a native number input: type/min/max constrain the
               spinner, and save/apply/test refuse a typed out-of-range value. -->
          <input
            v-if="isPenaltyKey(key)"
            type="number"
            :min="PENALTY_MIN"
            :max="PENALTY_MAX"
            :step="PENALTY_STEP"
            :value="draft[key] ?? ''"
            :disabled="isLocalEntrySelected"
            :placeholder="isLocalEntrySelected ? t('config.llm.localUnused') : ''"
            :aria-label="penaltyLabel(key)"
            :class="[
              'w-full rounded-md border border-solid bg-white px-2 py-1.5 font-mono text-xs text-gray-900 focus:border-theme-main focus:outline-none disabled:opacity-60 dark:bg-gray-900 dark:text-gray-100',
              isInvalidPenalty(key) ? 'border-red-400' : 'border-gray-200 dark:border-gray-700'
            ]"
            data-test="model-penalty-input"
            :data-key="key"
            inputmode="decimal"
            @keydown="onPenaltyKeydown"
            @input="onPenaltyInput(key, $event)"
            @change="clampPenalty(key)" />
          <!-- Output caps get the same bounded number input: the browser min is
               advisory, so save/apply/test also reject < 8192. Empty stays valid
               and keeps the provider default. -->
          <input
            v-else-if="isOutputCapKey(key)"
            type="number"
            :min="MIN_OUTPUT_TOKENS"
            step="1024"
            :value="draft[key] ?? ''"
            :disabled="isLocalEntrySelected"
            :placeholder="isLocalEntrySelected ? t('config.llm.localUnused') : ''"
            :aria-label="paramLabel(key)"
            :class="[
              'w-full rounded-md border border-solid bg-white px-2 py-1.5 font-mono text-xs text-gray-900 focus:border-theme-main focus:outline-none disabled:opacity-60 dark:bg-gray-900 dark:text-gray-100',
              isInvalidOutputCap(key) ? 'border-red-400' : 'border-gray-200 dark:border-gray-700'
            ]"
            data-test="model-output-cap-input"
            :data-key="key"
            inputmode="numeric"
            @input="onOutputCapInput(key, $event)" />
          <InputText
            v-else
            v-model="draft[key]"
            :type="isSecretKey(key) ? 'password' : 'text'"
            :disabled="isLocalEntrySelected"
            :placeholder="
              isLocalEntrySelected
                ? t('config.llm.localUnused')
                : isSecretKey(key)
                  ? secretConfigured(key)
                    ? t('config.llm.secretKeep')
                    : t('config.llm.secretInput')
                  : ''
            "
            :class="[
              'w-full font-mono text-xs disabled:opacity-60',
              missingRequired && (key === providerKey || key === nameKey) && !(draft[key] ?? '').trim()
                ? 'border-red-400'
                : ''
            ]"
            :autocomplete="isSecretKey(key) ? 'new-password' : 'off'"
            spellcheck="false" />
          <!-- The stored key is never sent to the browser: state it explicitly
               so an empty box does not read as "no key configured". -->
          <p
            v-if="isSecretKey(key) && !isLocalEntrySelected"
            class="m-0 text-[11px]"
            :class="
              secretConfigured(key) ? 'text-emerald-600 dark:text-emerald-400' : 'text-amber-600 dark:text-amber-400'
            "
            :data-test="`secret-state-${key}`">
            {{ secretConfigured(key) ? t('config.llm.secretConfigured') : t('config.llm.secretUnset') }}
          </p>
        </div>

        <div
          v-if="isLocalEntrySelected"
          class="flex flex-col gap-2 rounded-lg border border-gray-100 p-2 dark:border-gray-800"
          data-test="local-model-download">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <span class="text-xs font-semibold text-gray-500 dark:text-gray-400">
              {{ localDownload?.label || t('config.llm.localModel') }}
            </span>
            <Button
              v-if="localDownload?.state !== 'ready'"
              :label="
                localDownload?.state === 'downloading'
                  ? t('config.llm.localDownloading')
                  : t('config.llm.localDownload')
              "
              icon="pi pi-download"
              size="small"
              :loading="localDownloadBusy || localDownload?.state === 'downloading'"
              :disabled="localDownload?.state === 'downloading'"
              @click="downloadLocalModel" />
            <span
              v-else
              class="text-xs text-emerald-600 dark:text-emerald-400">
              {{ t('config.llm.localReady') }}
            </span>
          </div>
          <div
            v-if="localDownload?.state === 'downloading'"
            class="flex flex-col gap-1">
            <div class="h-1.5 w-full overflow-hidden rounded-full bg-gray-200 dark:bg-gray-700">
              <div
                class="h-full rounded-full bg-sky-500 transition-[width] duration-300"
                :style="{ width: `${localDownload.percent}%` }" />
            </div>
            <p class="m-0 text-[11px] text-gray-400 dark:text-gray-500">
              {{ localDownload.percent }}% · {{ formatDownloadSize(localDownload.downloaded_bytes) }} /
              {{ formatDownloadSize(localDownload.total_bytes) }} · {{ localDownload.files_done }}/{{
                localDownload.file_count
              }}
              {{ t('config.llm.localFiles') }}
            </p>
          </div>
          <p
            v-if="localDownloadError || localDownload?.state === 'error'"
            class="m-0 text-xs text-red-600 dark:text-red-400">
            {{ localDownloadError || localDownload?.error }}
          </p>
        </div>

        <div class="mt-1 flex items-center gap-2">
          <!-- The built-in local entry is read-only: it can be applied, never saved. -->
          <Button
            v-if="!isLocalEntrySelected"
            :label="t('config.llm.save')"
            icon="pi pi-save"
            size="small"
            outlined
            @click="saveProfile" />
          <Button
            :label="t('config.llm.apply')"
            icon="pi pi-check"
            size="small"
            @click="applyProfile" />
          <!-- Connectivity probe: same draft the Apply button would write, but
               it goes to /model/test and NOTHING is written. Disabled for the
               built-in local entry (no API parameters) and for the groups whose
               probe would need a media payload. -->
          <Button
            v-if="!isLocalEntrySelected"
            :label="t('config.llm.test')"
            icon="pi pi-bolt"
            size="small"
            outlined
            :loading="testing"
            :disabled="!canTest"
            :title="canTest ? t('config.llm.testHint') : t('config.llm.testUnsupported')"
            data-test="model-test"
            @click="runTest" />
          <!-- Delete stays in the same action row; the built-in local entry and
               the empty selection have nothing to delete. -->
          <Button
            v-if="!isLocalEntrySelected && selected"
            :label="t('config.llm.delete')"
            icon="pi pi-trash"
            size="small"
            severity="danger"
            text
            class="ml-auto"
            @click="deleteSelected" />
          <span
            v-if="flash"
            :class="[
              'text-xs',
              flashError ? 'text-red-600 dark:text-red-400' : 'text-emerald-600 dark:text-emerald-400'
            ]">
            {{ flash }}
          </span>
        </div>

        <!-- Probe result: the latency and the provider's own words (a refused
             probe carries WHY), kept until the next test or a profile switch. -->
        <p
          v-if="testResult"
          :class="[
            'm-0 rounded px-2 py-1 font-mono text-[11px] break-words',
            testResult.ok
              ? 'bg-emerald-50 text-emerald-700 dark:bg-emerald-900/30 dark:text-emerald-300'
              : 'bg-red-50 text-red-700 dark:bg-red-900/30 dark:text-red-300'
          ]"
          data-test="model-test-result">
          {{
            testResult.ok
              ? t('config.llm.testOk', { ms: testResult.latency_ms })
              : t('config.llm.testFailed', { ms: testResult.latency_ms })
          }}
          · {{ testResult.detail }}
        </p>
      </div>
      <div
        v-else
        class="flex items-center justify-center text-xs text-gray-400 dark:text-gray-500">
        {{ t('config.llm.empty') }}
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import LlmProfileRow from './LlmProfileRow.vue';
import { MAX_TOKEN_GUARD_KEYS } from '@/constants/env';
import { MAX_PROFILES_PER_GROUP } from '~/stores/llm-profiles';
import type { ModelRoleEffective, ModelTestResult } from '~/composables/env';
// Stable module specifiers so tests can vi.mock the composables (the unimport
// injection is compile-time and leaves bare symbols unmockable).
/* eslint-disable @typescript-eslint/no-restricted-imports */
import { testModelProfile } from '~/composables/env';
import { off, on } from '~/composables/mitt';
import type { LocalModelDownload, ModelDownloadUpdate } from '~/composables/model-downloads';
import { fetchModelDownloadsStatus, startModelDownload } from '~/composables/model-downloads';
/* eslint-enable @typescript-eslint/no-restricted-imports */

const props = defineProps<{
  /** Env group this panel manages (e.g. `MAIN_LLM`, `TTI`). */
  group: string;
  /** Keys of that group present in `.env` (the editable parameter set). */
  keys: string[];
  /** Live `.env` values for those keys (used to seed new profiles / infer the applied one). */
  values: Record<string, string>;
  /**
   * Secret key → whether the backend already stores a value. The VALUE is
   * never sent; the panel renders a write-only password field.
   */
  configuredSecrets?: Record<string, boolean>;
  /** Group heading shown above the panel. */
  groupTitle?: string;
  /**
   * Model-download family behind the built-in local entry. Defaults to the
   * group itself; the optional internal families reuse the auxiliary GGUF and
   * the per-role families reuse the main model.
   */
  downloadGroup?: string;
  /**
   * The family's effective judge/role model from `GET /sherry-config/model-roles`
   * (what this panel will actually serve, and where it is inherited from).
   */
  roleModel?: ModelRoleEffective | null;
}>();

const emit = defineEmits<{
  /** Request to apply a profile to `.env`; the parent performs the write and marks it active. */
  (e: 'apply', payload: { id: string; params: Record<string, string> }): void;
}>();

const { t } = useI18n();
/** Global confirmation-dialog service (ConfirmDialog is mounted in app.vue). */
const confirm = useConfirm();
/** Client-side model profiles (persisted, per group). */
const store = useLlmProfilesStore();

/** Collapsed by default; the header toggles it. */
const collapsed = ref(true);

/** Help popover for this category; closed by default (same click-to-read shape
 * as the nudge hint: hover tooltips are unreachable inside the model panel). */
const helpOpen = ref(false);

/** Group name → the four-language help message key. Every model category that
 * renders this manager has one; plain env groups never reach this component. */
const GROUP_HELP_KEYS: Record<string, string> = {
  MAIN_LLM: 'config.llm.modelHelp.main',
  AUXILIARY_LLM: 'config.llm.modelHelp.auxiliary',
  TASKFLOW_LLM: 'config.llm.modelHelp.taskflow',
  COMPRESSION_LLM: 'config.llm.modelHelp.compression',
  EXECUTOR_LLM: 'config.llm.modelHelp.executor',
  RESEARCHER_LLM: 'config.llm.modelHelp.researcher',
  REVIEWER_LLM: 'config.llm.modelHelp.reviewer',
  LIBRARIAN_LLM: 'config.llm.modelHelp.librarian',
  ITTT: 'config.llm.modelHelp.ittt',
  VTTT: 'config.llm.modelHelp.vttt',
  TTI: 'config.llm.modelHelp.tti',
  RERANKER: 'config.llm.modelHelp.reranker',
  EMBEDDING: 'config.llm.modelHelp.embedding',
  STT: 'config.llm.modelHelp.stt'
};
const groupHelpKey = computed(() => GROUP_HELP_KEYS[props.group] ?? '');

/** Profiles of this group (reactive). */
const profiles = computed(() => store.listFor(props.group));

/**
 * The model-download family behind this panel's built-in local entry. The
 * optional internal families (TaskFlow decisions / compression) reuse the
 * auxiliary GGUF, so their download box reports that family.
 */
const downloadFamily = computed(() => props.downloadGroup || props.group);

// Stored data may exceed the cap (older payloads / hand-edited storage):
// trim once on panel setup, by creation time, keeping the oldest entries.
store.trimGroup(props.group);

/**
 * Provider and model-API-name are mandatory: an empty one cannot be saved or
 * applied (the backend cannot build a client from it). The built-in local
 * entry is exempt — it carries no API parameters by design.
 */
const missingRequired = computed<boolean>(() => {
  if (!selected.value || isLocalEntrySelected.value) return false;
  return props.keys.some(
    key => (key === providerKey.value || key === nameKey.value) && !(draft.value[key] ?? '').trim()
  );
});

/** At the per-group cap: the add button is disabled (and `add` refuses). */
const atCapacity = computed(() => profiles.value.length >= MAX_PROFILES_PER_GROUP);

/** Currently selected profile id (the right column edits this one). */
const selectedId = ref<string | null>(profiles.value[0]?.id ?? null);
/** Working copy of the selected profile's parameters. */
const draft = ref<Record<string, string>>({});
/** Transient "saved" confirmation text. */
const flash = ref('');
let flashTimer: ReturnType<typeof setTimeout> | null = null;

/** Synthetic id of the built-in local-model entry (never persisted as a profile). */
const LOCAL_ENTRY_ID = 'builtin:local';

const localFlagKey = computed(() => props.keys.find(k => k.endsWith('_MODEL_LOCAL')));

/** Parameter keys shown as inputs: the local flag never is (it is derived on apply). */
const paramKeys = computed(() => props.keys.filter(k => k !== localFlagKey.value));

/**
 * Whether a parameter carries the 200K context-window floor the backend refuses
 * to start below (only MAIN_LLM / AUXILIARY_LLM are guarded, not every
 * `*_MAX_TOKEN` key — the hint must not cry wolf on the free ones).
 * @param key
 */
const guardedTokenKey = (key: string): boolean => (MAX_TOKEN_GUARD_KEYS as readonly string[]).includes(key);

/** Sampling penalty range shared by the input attributes and the save guard. */
const PENALTY_MIN = -2;
const PENALTY_MAX = 2;
const PENALTY_STEP = 0.1;

/**
 * Whether a parameter is a per-model repetition-penalty override.
 * @param key
 */
const isPenaltyKey = (key: string): boolean => key.endsWith('_FREQUENCY_PENALTY') || key.endsWith('_PRESENCE_PENALTY');

/**
 * Localized label for a penalty field; other parameters keep their raw env key.
 * @param key
 */
const penaltyLabel = (key: string): string =>
  key.endsWith('_FREQUENCY_PENALTY') ? t('config.llm.frequencyPenalty') : t('config.llm.presencePenalty');

/**
 * Localized label for one parameter field. The raw env key stays available as
 * the label's tooltip and, for unknown keys, as the label itself.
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
 * One-line explanation of a parameter field ('' when the field has none or is
 * covered by a dedicated hint — the 200K floor / penalty range / output cap
 * are rendered by their own paragraphs).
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
 * Whether the draft's penalty value is non-empty and outside the valid range.
 * Empty is valid (it means "use the global default").
 * @param key
 */
const isInvalidPenalty = (key: string): boolean => {
  const raw = (draft.value[key] ?? '').trim();
  if (!raw) return false;
  const value = Number(raw);
  return !Number.isFinite(value) || value < PENALTY_MIN || value > PENALTY_MAX;
};

/** Penalty fields currently blocking save/apply/test. */
const invalidPenaltyKeys = computed(() => props.keys.filter(key => isPenaltyKey(key) && isInvalidPenalty(key)));

/** The 8K business floor shared by every ``*_MAX_OUTPUT_TOKEN`` field. */
const MIN_OUTPUT_TOKENS = 8192;

/**
 * Whether a parameter is a per-family output cap.
 * @param key
 */
const isOutputCapKey = (key: string): boolean => key.endsWith('_MAX_OUTPUT_TOKEN');

/**
 * The draft's corresponding context window (`*_MAX_OUTPUT_TOKEN` →
 * `*_MAX_TOKEN`), or null when the family leaves it empty.
 * @param key Output-cap key.
 */
const outputCapWindow = (key: string): number | null => {
  const windowKey = key.replace('_MAX_OUTPUT_TOKEN', '_MAX_TOKEN');
  const raw = String(draft.value[windowKey] ?? '').trim();
  if (!raw) return null;
  const value = Number(raw);
  return Number.isFinite(value) && value > 0 ? value : null;
};

/**
 * Whether the draft's output cap is non-empty, below the 8K floor, or not
 * smaller than its model's context window. Empty is valid (provider default).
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
 * Keep the output-cap draft as a STRING: `v-model` on type=number casts the
 * value to a number, which would leak into the string-typed apply payload.
 * @param key
 * @param event Input event.
 */
const onOutputCapInput = (key: string, event: Event): void => {
  draft.value = {
    ...draft.value,
    [key]: (event.target as HTMLInputElement).value
  };
};

/** Output-cap fields currently blocking save/apply/test. */
const invalidOutputCapKeys = computed(() => props.keys.filter(key => isOutputCapKey(key) && isInvalidOutputCap(key)));

/**
 * Reject a non-numeric keystroke BEFORE it reaches the input. `type=number`
 * still admits `e`/`E`/`+` (scientific notation), which parse as a number but
 * are not what a penalty field means; modifiers stay untouched so copy/paste
 * and select-all keep working.
 * @param event Keydown event.
 */
const onPenaltyKeydown = (event: KeyboardEvent): void => {
  if (event.ctrlKey || event.metaKey || event.altKey) return;
  if (event.key.length > 1) return; // Backspace / Arrow / Tab / Enter / …
  if (!/^[0-9.-]$/.test(event.key)) event.preventDefault();
};

/**
 * Accept only digits / one dot / a leading minus, and clamp a complete
 * out-of-range number as it is typed. A lone "-" stays in the draft so a
 * negative value can be completed; save/apply/test still treat it as invalid
 * until it parses.
 * @param key
 * @param event Native input event.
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
    // The browser hands back "" for an unparseable number, but a pasted
    // multi-dot / multi-sign string can still slip through in some engines.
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
 * Empty and non-numeric input become empty, i.e. "unset".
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

/**
 * The built-in "local model" entry: the group's live `.env` parameters with the
 * local flag forced on. Read-only in the UI (disabled inputs, no Save) but
 * applicable like any other model; absent for groups without a local flag.
 */
const localEntry = computed(() => {
  const key = localFlagKey.value;
  if (!key) return null;
  // The API parameters are UNUSED in local mode (the backend runs its bundled
  // model and never reads them), so the entry shows them empty instead of
  // mirroring the remote values; applying writes ONLY the flag and leaves the
  // group's other keys untouched, so switching back to a cloud model keeps the
  // original configuration.
  const params: Record<string, string> = {};
  for (const k of props.keys) params[k] = k === key ? 'true' : '';
  return { id: LOCAL_ENTRY_ID, label: t('config.llm.localModel'), params };
});

/** Left-column rows: the built-in local entry first, then the saved profiles. */
const listEntries = computed(() => {
  // Rows are labelled by the model's API name (what the backend actually
  // calls); the stored label is only a fallback for entries whose API name is
  // still empty.
  const entries: Array<{ id: string; label: string; params: Record<string, string> }> = [
    ...profiles.value.map(p => ({
      id: p.id,
      label: p.params[nameKey.value] || p.label || t('config.llm.unnamed'),
      params: p.params
    }))
  ];
  if (localEntry.value) entries.unshift(localEntry.value);
  return entries;
});

/** Saved-profile rows (listEntries without the pinned built-in entry). */
const profileRows = computed(() => listEntries.value.filter(e => e.id !== LOCAL_ENTRY_ID));

/** Whether the built-in local entry is the one being viewed. */
const isLocalEntrySelected = computed(() => selectedId.value === LOCAL_ENTRY_ID);

// ── Local-model prefetch progress (the built-in local entry) ──────────────
// The runtime downloads lazily on first use; this panel can prefetch the same
// files and show byte progress. The worker pushes `model_download_updated`
// frames to every live socket (no polling); this panel takes one REST snapshot
// when it opens and after a socket reconnect.
const localDownload = ref<LocalModelDownload | null>(null);
const localDownloadBusy = ref(false);
const localDownloadError = ref('');
/** Bumped by every pushed frame; a slower REST snapshot must not regress it. */
let localFrameSeq = 0;

/**
 * Human-readable bytes for the download line.
 * @param bytes
 */
function formatDownloadSize(bytes: number): string {
  if (bytes >= 1024 ** 3) return `${(bytes / 1024 ** 3).toFixed(1)} GB`;
  return `${Math.max(0, Math.round(bytes / 1024 ** 2))} MB`;
}

async function refreshLocalDownload(): Promise<void> {
  if (!isLocalEntrySelected.value) return;
  const seqAtRequest = localFrameSeq;
  try {
    const payload = await fetchModelDownloadsStatus();
    // A frame that arrived while the request was in flight is newer.
    if (seqAtRequest !== localFrameSeq) return;
    localDownload.value = payload?.models?.[downloadFamily.value] ?? null;
    localDownloadError.value = '';
  } catch {
    localDownloadError.value = t('config.llm.localDownloadError');
  }
}

function applyLocalDownloadFrame(payload: unknown): void {
  const content = (payload as ModelDownloadUpdate | null)?.content;
  if (content?.kind !== 'local' || content.family !== downloadFamily.value || !content.status) return;
  localFrameSeq += 1;
  localDownload.value = content.status;
  localDownloadError.value = '';
}

function refreshOnSocketConnect(): void {
  if (isLocalEntrySelected.value) void refreshLocalDownload();
}

async function downloadLocalModel(): Promise<void> {
  localDownloadBusy.value = true;
  localDownloadError.value = '';
  const seqAtRequest = localFrameSeq;
  try {
    const state = await startModelDownload(downloadFamily.value);
    if (state && seqAtRequest === localFrameSeq) localDownload.value = state;
  } catch {
    localDownloadError.value = t('config.llm.localDownloadError');
  } finally {
    localDownloadBusy.value = false;
  }
}

watch(
  isLocalEntrySelected,
  selected => {
    if (selected) void refreshLocalDownload();
  },
  { immediate: true }
);
on('ws:model_download_updated', applyLocalDownloadFrame);
on('ws:connected', refreshOnSocketConnect);
onBeforeUnmount(() => {
  off('ws:model_download_updated', applyLocalDownloadFrame);
  off('ws:connected', refreshOnSocketConnect);
});

/** The viewed entry: a saved profile, or the built-in local model. */
const selected = computed(() =>
  isLocalEntrySelected.value ? localEntry.value : store.byId(props.group, selectedId.value)
);

/**
 * API keys are write-only: the backend never returns their value.
 * @param key
 */
const isSecretKey = (key: string): boolean => key.endsWith('_API_KEY');

/**
 * Whether a secret is already stored — either the backend reports one
 * (``configuredSecrets``) or the selected client profile still carries a key
 * the user typed earlier. The value itself is never rendered.
 * @param key
 */
const secretConfigured = (key: string): boolean =>
  props.configuredSecrets?.[key] === true || !!selected.value?.params[key]?.trim();

/** The provider key of this group (any `*_PROVIDER` variant, e.g. `ITTT_model_PROVIDER`). */
const providerKey = computed(() => props.keys.find(k => k.endsWith('_PROVIDER')) ?? '');
/** The model-name key of this group (`*_API_NAME` wins over `*_NAME`). */
const nameKey = computed(
  () => props.keys.find(k => k.endsWith('_API_NAME')) ?? props.keys.find(k => k.endsWith('_NAME')) ?? ''
);

/** The two optional internal families the backend can follow the auxiliary model with. */
const INTERNAL_FAMILIES = ['TASKFLOW_LLM', 'COMPRESSION_LLM'] as const;
const isInternalFamily = computed(() => (INTERNAL_FAMILIES as readonly string[]).includes(props.group));

/** Per-role subagent families: an empty family keeps the role's own tier. */
const ROLE_FAMILIES = ['EXECUTOR_LLM', 'RESEARCHER_LLM', 'REVIEWER_LLM', 'LIBRARIAN_LLM'] as const;
const isRoleFamily = computed(() => (ROLE_FAMILIES as readonly string[]).includes(props.group));

/**
 * True when this internal family is UNCONFIGURED, i.e. its provider and API
 * base are both empty and the backend factory falls back to the auxiliary
 * model. Shown as a badge so the empty form is not mistaken for "broken".
 */
const followsAuxiliary = computed(() => {
  if (!isInternalFamily.value) return false;
  const baseKey = props.keys.find(k => k.endsWith('_API_BASE'));
  const provider = (draft.value[providerKey.value] ?? '').trim();
  const base = baseKey ? (draft.value[baseKey] ?? '').trim() : '';
  return !provider && !base;
});

/**
 * True when this ROLE family is unconfigured (no provider / API base / local
 * switch): the child keeps the role definition's own model tier — the shipped
 * roles use the auxiliary model. The precise effective model arrives from the
 * backend when the read succeeds (`roleModel`); the badge alone is the
 * offline-safe statement.
 */
const followsRoleDefault = computed(() => {
  if (!isRoleFamily.value) return false;
  const baseKey = props.keys.find(k => k.endsWith('_API_BASE'));
  const localKey = props.keys.find(k => k.endsWith('_MODEL_LOCAL'));
  const provider = (draft.value[providerKey.value] ?? '').trim();
  const base = baseKey ? (draft.value[baseKey] ?? '').trim() : '';
  const local = localKey ? (draft.value[localKey] ?? '').toLowerCase() === 'true' : false;
  return !provider && !base && !local;
});

/** The "effective model — source" line under the role-family header. */
const roleEffectiveText = computed(() => {
  const row = props.roleModel;
  if (!row) return '';
  const source = t(`config.llm.source.${row.source}`);
  return row.effective_model
    ? t('config.llm.effectiveModel', { model: row.effective_model, source })
    : t('config.llm.effectiveModelDepth');
});

/**
 * True when the profile is the one applied to `.env` for this group.
 * @param profile
 * @param profile.id
 * @param profile.params
 */
const isActive = (profile: { id: string; params: Record<string, string> }): boolean => {
  if (store.activeIdFor(props.group) === profile.id) return true;
  // Built-in local entry: with no marker, it is the active one when `.env`
  // already runs this group in local mode.
  if (profile.id === LOCAL_ENTRY_ID) {
    const key = localFlagKey.value;
    return store.activeIdFor(props.group) === null && !!key && (props.values[key] ?? '').toLowerCase() === 'true';
  }
  // No marker yet (fresh browser): fall back to comparing with the live .env,
  // so the dot is honest instead of absent until the first apply.
  if (store.activeIdFor(props.group) !== null) return false;
  const name = profile.params[nameKey.value] ?? '';
  const provider = profile.params[providerKey.value] ?? '';
  return !!name && name === props.values[nameKey.value] && (!provider || provider === props.values[providerKey.value]);
};

/** Load the selected profile's parameters into the draft (missing keys fall back to .env). */
const syncDraft = () => {
  const profile = selected.value;
  const next: Record<string, string> = {};
  for (const key of props.keys) {
    // Secret values are never rendered: the box always starts empty and the
    // profile's stored key (if any) is used only when applying.
    next[key] = isSecretKey(key) ? '' : (profile?.params[key] ?? props.values[key] ?? '');
  }
  draft.value = next;
};
// Keep the built-in entry's read-only display in sync with the live `.env`.
watch(
  () => props.values,
  () => {
    if (isLocalEntrySelected.value) syncDraft();
  },
  { deep: true }
);

watch(selectedId, syncDraft);
watch(() => props.keys.join('|'), syncDraft);
syncDraft();

/**
 * Show a transient inline confirmation.
 * @param text
 */
const flashError = ref(false);
/**
 * Show a transient inline confirmation / error.
 * @param text
 * @param isError Render in red and keep it a little longer.
 */
const showFlash = (text: string, isError = false) => {
  flash.value = text;
  flashError.value = isError;
  if (flashTimer) clearTimeout(flashTimer);
  flashTimer = setTimeout(
    () => {
      flash.value = '';
      flashError.value = false;
    },
    isError ? 3000 : 2000
  );
};

/**
 * Groups the backend can probe (`server/service/model_test_service.py`): the
 * chat families, embeddings and the cloud reranker. The media groups need a real
 * image / audio payload, so their button stays disabled with a reason.
 */
const TESTABLE_GROUPS = [
  'MAIN_LLM',
  'AUXILIARY_LLM',
  'TASKFLOW_LLM',
  'COMPRESSION_LLM',
  'EXECUTOR_LLM',
  'RESEARCHER_LLM',
  'REVIEWER_LLM',
  'LIBRARIAN_LLM',
  'EMBEDDING',
  'RERANKER'
] as const;

/** Whether the Test button can run for the current group / selection. */
const canTest = computed(
  () => !isLocalEntrySelected.value && (TESTABLE_GROUPS as readonly string[]).includes(props.group)
);

/** Last probe result (cleared when another profile is selected). */
const testResult = ref<ModelTestResult | null>(null);
const testing = ref(false);
// Switching rows drops the previous probe's verdict (it belonged to that entry).
watch(selectedId, () => {
  testResult.value = null;
});

/**
 * Probe the endpoint with what is on screen (nothing is written to .env).
 * A null answer means the request itself failed (backend down) — shown as a
 * failed probe so the button never looks inert.
 */
const runTest = async () => {
  if (!canTest.value || testing.value) return;
  if (missingRequired.value) {
    showFlash(t('config.llm.requiredMissing'), true);
    return;
  }
  if (invalidPenaltyKeys.value.length) {
    showFlash(t('config.llm.penaltyRange'), true);
    return;
  }
  if (invalidOutputCapKeys.value.length) {
    showFlash(t('config.llm.outputCapRange', { min: MIN_OUTPUT_TOKENS }), true);
    return;
  }
  testing.value = true;
  testResult.value = null;
  // A blank password box is not "no key": use this profile's stored key when
  // it has one, otherwise the backend fills it from .models.
  const testParams: Record<string, string> = { ...draft.value };
  for (const key of props.keys) {
    if (!isSecretKey(key) || (testParams[key] ?? '').trim()) continue;
    const stored = (selected.value?.params[key] ?? '').trim();
    if (stored) testParams[key] = selected.value!.params[key]!;
  }
  try {
    const result = await testModelProfile(props.group, testParams);
    testResult.value = result ?? {
      supported: true,
      ok: false,
      latency_ms: 0,
      detail: t('config.llm.testRequestFailed'),
      model: ''
    };
  } finally {
    testing.value = false;
  }
};

/**
 * Create an EMPTY profile and select it.
 *
 * Nothing is seeded from the live `.env`: a new entry is a blank form the user
 * fills in (a prefilled copy of the applied model was easy to save by accident
 * and hid which fields were actually new).
 */
const addModel = () => {
  const params: Record<string, string> = {};
  for (const key of props.keys) params[key] = '';
  const id = store.add(props.group, t('config.llm.unnamed'), params);
  if (id === null) return; // cap reached between render and click
  selectedId.value = id;
  showFlash('');
};

/**
 * Select a profile for editing.
 * @param id
 */
const selectModel = (id: string) => {
  selectedId.value = id;
};

/** Persist the edited parameters into the selected profile (client-side only). */
const saveProfile = () => {
  if (!selected.value || isLocalEntrySelected.value) return; // built-in entry is not saveable
  if (missingRequired.value) {
    showFlash(t('config.llm.requiredMissing'), true);
    return;
  }
  if (invalidPenaltyKeys.value.length) {
    showFlash(t('config.llm.penaltyRange'), true);
    return;
  }
  if (invalidOutputCapKeys.value.length) {
    showFlash(t('config.llm.outputCapRange', { min: MIN_OUTPUT_TOKENS }), true);
    return;
  }
  const params: Record<string, string> = { ...draft.value };
  // An empty password box means "keep the key this profile already carries";
  // it must not erase it from the client-side profile.
  for (const key of props.keys) {
    if (isSecretKey(key) && !(params[key] ?? '').trim()) {
      params[key] = selected.value?.params[key] ?? '';
    }
  }
  store.update(props.group, selected.value!.id, {
    label: params[nameKey.value] || selected.value.label,
    params
  });
  showFlash(t('config.llm.saved'));
};

/** Ask the parent to write the draft into `.env` (parent marks it active on success). */
/**
 * Apply payload for an entry: the built-in local entry writes only the flag on,
 * a saved profile writes its parameters with the flag off.
 * @param entry
 * @param entry.id
 * @param entry.params
 */
const payloadFor = (entry: { id: string; params: Record<string, string> }): Record<string, string> => {
  const flagKey = localFlagKey.value;
  if (entry.id === LOCAL_ENTRY_ID) return flagKey ? { [flagKey]: 'true' } : {};
  const params: Record<string, string> = { ...entry.params };
  if (flagKey) params[flagKey] = 'false';
  // A blank secret means "leave whatever .models already stores"; sending ""
  // would wipe a credential the browser was never given.
  for (const key of props.keys) {
    if (isSecretKey(key) && !(params[key] ?? '').trim()) delete params[key];
  }
  return params;
};

/**
 * Delete the selected saved profile. When entries remain, the PREVIOUS one is
 * applied automatically (falling back to the first survivor when the deleted
 * row was the topmost), so the group always keeps an applied model.
 */
const performDelete = () => {
  const entry = selected.value;
  if (!entry || isLocalEntrySelected.value) return;
  const order = listEntries.value;
  const index = order.findIndex(e => e.id === entry.id);
  const fallback = order[index - 1] ?? order[index + 1] ?? null;
  store.remove(props.group, entry.id);
  if (fallback) {
    selectedId.value = fallback.id;
    emit('apply', { id: fallback.id, params: payloadFor(fallback) });
    return;
  }
  // No saved profile left: fall back to the built-in local model when the
  // group has one, so the group is never left without an applied model.
  if (localEntry.value) {
    selectedId.value = localEntry.value.id;
    emit('apply', { id: localEntry.value.id, params: payloadFor(localEntry.value) });
    return;
  }
  selectedId.value = null;
};

/** Delete asks for confirmation first (global ConfirmDialog via useConfirm). */
const deleteSelected = () => {
  const entry = selected.value;
  if (!entry || isLocalEntrySelected.value) return;
  // Ask with the row's DISPLAY label (the model API name), matching the list.
  const displayName = profileRows.value.find(row => row.id === entry.id)?.label ?? entry.label;
  confirm.require({
    header: t('common.confirmDelete'),
    message: t('config.llm.deleteConfirm', { name: displayName }),
    acceptProps: { label: t('common.delete'), severity: 'danger', icon: 'pi pi-trash' },
    rejectProps: { label: t('common.cancel'), severity: 'secondary' },
    accept: performDelete
  });
};

const applyProfile = () => {
  if (!selected.value) return;
  if (missingRequired.value) {
    showFlash(t('config.llm.requiredMissing'), true);
    return;
  }
  if (invalidPenaltyKeys.value.length) {
    showFlash(t('config.llm.penaltyRange'), true);
    return;
  }
  if (invalidOutputCapKeys.value.length) {
    showFlash(t('config.llm.outputCapRange', { min: MIN_OUTPUT_TOKENS }), true);
    return;
  }
  const flagKey = localFlagKey.value;
  // The built-in local entry needs NO API parameters (the backend ignores them
  // in local mode): apply writes only the flag, leaving the group's other keys
  // in `.env` untouched. A saved profile applies what is on screen (its draft)
  // with the flag turned off — the applied entry decides the flag, never a
  // typed value.
  const params: Record<string, string> = isLocalEntrySelected.value
    ? payloadFor(selected.value)
    : { ...draft.value, ...(flagKey ? { [flagKey]: 'false' } : {}) };
  if (!isLocalEntrySelected.value) {
    for (const key of props.keys) {
      if (!isSecretKey(key)) continue;
      const typed = (draft.value[key] ?? '').trim();
      const stored = (selected.value?.params[key] ?? '').trim();
      if (typed) params[key] = draft.value[key]!;
      else if (stored) params[key] = selected.value!.params[key]!;
      else delete params[key];
    }
  }
  emit('apply', { id: selected.value.id, params });
};

onBeforeUnmount(() => {
  if (flashTimer) clearTimeout(flashTimer);
});
</script>
