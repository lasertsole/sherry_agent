<template>
  <div class="flex h-full flex-col gap-4 overflow-y-auto p-1">
    <p class="m-0 text-xs text-gray-500 dark:text-gray-400">
      {{ t('highRiskGuard.hint') }}
    </p>

    <div
      v-if="!sessionId"
      class="rounded-lg border border-dashed border-gray-300 p-4 text-sm text-gray-400 dark:text-gray-500 dark:border-gray-700">
      {{ t('highRiskGuard.noSession') }}
    </div>

    <template v-else>
      <p
        v-if="error"
        class="m-0 text-sm text-red-600 dark:text-red-400"
        data-test="high-risk-error">
        {{ error }}
      </p>

      <!-- Keyword registry -->
      <div class="flex items-center justify-between gap-2">
        <span class="text-sm font-semibold text-gray-700 dark:text-gray-200">
          {{ t('highRiskGuard.keywords') }}
        </span>
        <Button
          icon="pi pi-refresh"
          size="small"
          text
          :aria-label="t('highRiskGuard.refresh')"
          :loading="loading"
          @click="load" />
      </div>

      <div class="flex flex-col gap-2">
        <div class="flex gap-2">
          <InputText
            v-model="draft"
            :placeholder="t('highRiskGuard.addPlaceholder')"
            class="flex-1"
            size="small"
            data-test="high-risk-keyword-input"
            @keyup.enter="addKeyword" />
          <Button
            :label="t('highRiskGuard.add')"
            size="small"
            :disabled="!canAdd"
            :loading="busy"
            @click="addKeyword" />
        </div>
        <small
          v-if="draft.length > 0 && draft.trim().length < 3"
          class="text-xs text-red-500">
          {{ t('highRiskGuard.tooShort') }}
        </small>
      </div>

      <div
        v-if="keywords.length === 0"
        class="rounded-lg border border-dashed border-gray-300 p-4 text-center text-sm text-gray-400 dark:text-gray-500 dark:border-gray-700">
        {{ t('highRiskGuard.empty') }}
      </div>
      <div
        v-else
        class="flex flex-col gap-2">
        <div
          v-for="entry in keywords"
          :key="`${entry.scope}:${entry.keyword}`"
          class="rounded-lg border border-gray-100 p-3 dark:border-gray-800"
          :data-test="`high-risk-keyword-${entry.keyword}`">
          <div class="flex items-center justify-between gap-2">
            <span class="break-all font-mono text-sm text-gray-800 dark:text-gray-100">{{ entry.keyword }}</span>
            <span class="flex shrink-0 items-center gap-1">
              <Tag
                :value="tagLabel(entry)"
                :severity="tagSeverity(entry)" />
              <Button
                v-if="entry.id !== null"
                icon="pi pi-trash"
                size="small"
                text
                severity="danger"
                :aria-label="t('highRiskGuard.delete')"
                @click="removeKeyword(entry)" />
            </span>
          </div>
          <div class="mt-2 flex flex-wrap items-center gap-2 text-xs text-gray-500 dark:text-gray-400">
            <span>{{ sourceLabel(entry.source) }}</span>
            <span>·</span>
            <span>{{ entry.scope }}</span>
            <Button
              v-if="entry.executed"
              :label="t('highRiskGuard.reset')"
              size="small"
              text
              @click="resetKeyword(entry.keyword)" />
            <Button
              :label="entry.policy === 'block' ? t('highRiskGuard.allow') : t('highRiskGuard.block')"
              size="small"
              text
              @click="togglePolicy(entry)" />
          </div>
          <div
            v-if="entry.executed && entry.result_summary"
            class="mt-1 break-all text-xs text-gray-400 dark:text-gray-500">
            {{ t('highRiskGuard.summary') }}: {{ entry.result_summary }}
          </div>
        </div>
      </div>

      <Divider class="my-2" />

      <!-- Executed-operation ledger -->
      <span class="text-sm font-semibold text-gray-700 dark:text-gray-200">
        {{ t('highRiskGuard.ops') }}
      </span>
      <div
        v-if="ops.length === 0"
        class="rounded-lg border border-dashed border-gray-300 p-4 text-center text-sm text-gray-400 dark:text-gray-500 dark:border-gray-700">
        {{ t('highRiskGuard.noOps') }}
      </div>
      <div
        v-else
        class="flex flex-col gap-2">
        <div
          v-for="op in ops"
          :key="op.id"
          class="rounded-lg border border-red-100 p-3 dark:border-red-900"
          :data-test="`high-risk-op-${op.id}`">
          <div class="flex items-center justify-between gap-2">
            <span class="break-all font-mono text-sm text-gray-800 dark:text-gray-100">{{ op.tool_name }}</span>
            <Button
              icon="pi pi-trash"
              size="small"
              text
              severity="danger"
              :aria-label="t('highRiskGuard.delete')"
              @click="removeOp(op.id)" />
          </div>
          <div class="mt-1 break-all font-mono text-xs text-gray-500 dark:text-gray-400">{{ op.args_preview }}</div>
          <div class="mt-1 break-all text-xs text-gray-400 dark:text-gray-500">
            {{ formatTime(op.executed_at) }} · {{ op.result_summary }}
          </div>
        </div>
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import { logUtil } from '~/utils/log';
import { computed, onMounted, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import messages from '@/i18n/locales/components/HighRiskGuardPanel.json';

import type { HighRiskKeyword, HighRiskOp } from '~/composables/highRiskGuard';

/**
 * The session's high-risk guard (shield in the toolbar):
 *
 * - the keyword registry: a `block` keyword makes any tool call whose arguments
 *   contain it ask a human (main) or bubble [NEEDS_APPROVAL] out of a child; an
 *   `allow` keyword is never scanned;
 * - the executed-operation ledger: an exact high-risk call (PTC / MCP) that ran
 *   once is refused on a repeat (the verify-retest guard) until its row is deleted;
 * - a keyword that has EXECUTED is refused on a repeat until its marker is reset.
 *
 * All state lives on the backend store; this panel is the human view over it.
 */
const { t } = useI18n({ useScope: 'local', messages });

const props = defineProps<{ payload?: { sessionId?: string } }>();
const sessionId = String(props.payload?.sessionId || '');

const keywords = ref<HighRiskKeyword[]>([]);
const ops = ref<HighRiskOp[]>([]);
const draft = ref('');
const loading = ref(false);
const busy = ref(false);
const error = ref('');

const canAdd = computed(() => draft.value.trim().length >= 3 && !busy.value);

/**
 * Surface a failed mutation: the backend's own message wins (it names the
 * validation rule), else the caller's generic label.
 * @param result The mutation result.
 * @param result.message
 * @param fallback The generic label.
 */
function fail(result: { message?: string }, fallback: string): void {
  error.value = result.message || fallback;
}

/** Read the keywords + ledger. */
async function load(): Promise<void> {
  if (!sessionId) return;
  loading.value = true;
  error.value = '';
  try {
    const snapshot = await readHighRiskGuard(sessionId);
    keywords.value = snapshot.keywords;
    ops.value = snapshot.ops;
  } catch {
    error.value = t('highRiskGuard.loadError');
  } finally {
    loading.value = false;
  }
}

/** Register the drafted keyword (session scope) and reload. */
async function addKeyword(): Promise<void> {
  if (!canAdd.value) return;
  busy.value = true;
  error.value = '';
  try {
    const result = await addHighRiskKeyword(sessionId, draft.value.trim());
    if (!result.success) {
      fail(result, t('highRiskGuard.saveError'));
      return;
    }
    draft.value = '';
    await load();
  } catch (e) {
    logUtil.e('[HighRiskGuardPanel] save keyword failed:', e);
    error.value = t('highRiskGuard.saveError');
  } finally {
    busy.value = false;
  }
}

/**
 * Flip one keyword between block and allow.
 * @param entry
 */
async function togglePolicy(entry: HighRiskKeyword): Promise<void> {
  const policy = entry.policy === 'block' ? 'allow' : 'block';
  const result = await setHighRiskKeywordPolicy(sessionId, entry.keyword, policy);
  if (!result.success) fail(result, t('highRiskGuard.saveError'));
  await load();
}

/**
 * Clear an executed marker (one more run allowed).
 * @param keyword
 */
async function resetKeyword(keyword: string): Promise<void> {
  const result = await resetHighRiskKeyword(sessionId, keyword);
  if (!result.success) fail(result, t('highRiskGuard.saveError'));
  await load();
}

/**
 * Delete one keyword row (a built-in override returns to the default).
 * @param entry
 */
async function removeKeyword(entry: HighRiskKeyword): Promise<void> {
  if (entry.id === null) return;
  const result = await removeHighRiskKeyword(sessionId, entry.id);
  if (!result.success) fail(result, t('highRiskGuard.saveError'));
  await load();
}

/**
 * Delete one ledger row (allows an exact repeat).
 * @param id
 */
async function removeOp(id: number): Promise<void> {
  const result = await removeHighRiskOp(sessionId, id);
  if (!result.success) fail(result, t('highRiskGuard.saveError'));
  await load();
}

function tagLabel(entry: HighRiskKeyword): string {
  if (entry.executed) return t('highRiskGuard.executed');
  return entry.policy === 'allow' ? t('highRiskGuard.allowTag') : t('highRiskGuard.blockTag');
}

function tagSeverity(entry: HighRiskKeyword): 'success' | 'warn' | 'danger' {
  if (entry.executed) return 'warn';
  return entry.policy === 'allow' ? 'success' : 'danger';
}

function sourceLabel(source: string): string {
  if (source === 'builtin') return t('highRiskGuard.sourceBuiltin');
  if (source === 'agent') return t('highRiskGuard.sourceAgent');
  return t('highRiskGuard.sourceUser');
}

function formatTime(seconds: number): string {
  return new Date(seconds * 1000).toLocaleString();
}

onMounted(() => {
  void load();
});
</script>
