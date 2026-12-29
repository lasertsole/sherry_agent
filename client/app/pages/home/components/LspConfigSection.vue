<template>
  <div
    class="flex flex-col gap-4 min-w-[320px]"
    data-test="lsp-config">
    <p
      v-if="error"
      class="m-0 text-sm text-red-600 dark:text-red-400"
      data-test="lsp-error">
      {{ error }}
    </p>

    <p class="m-0 text-xs text-gray-500 dark:text-gray-400">
      {{ t('lspConfig.root') }} <span class="font-mono">{{ root || '—' }}</span>
    </p>

    <!-- Global (builtin + skill) declarations: read-only reference. -->
    <section class="flex flex-col gap-2 rounded-lg border border-gray-100 dark:border-gray-800 p-3">
      <div class="flex items-center justify-between gap-2">
        <span class="text-sm font-semibold text-gray-700 dark:text-gray-200">
          {{ t('lspConfig.global') }}
        </span>
        <Button
          :label="t('lspConfig.refresh')"
          icon="pi pi-refresh"
          size="small"
          text
          severity="secondary"
          :loading="loading"
          data-test="lsp-refresh"
          @click="load" />
      </div>
      <small class="text-xs text-gray-400 dark:text-gray-500">{{ t('lspConfig.globalHint') }}</small>
      <div class="overflow-x-auto">
        <table class="w-full text-left text-xs">
          <thead class="text-gray-400 dark:text-gray-500">
            <tr>
              <th class="py-1 pr-2">{{ t('lspConfig.language') }}</th>
              <th class="py-1 pr-2">{{ t('lspConfig.command') }}</th>
              <th class="py-1 pr-2">{{ t('lspConfig.extensions') }}</th>
              <th class="py-1 pr-2">{{ t('lspConfig.source') }}</th>
              <th class="py-1">{{ t('lspConfig.installed') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="entry in globalServers"
              :key="`global-${entry.language}`"
              class="border-t border-gray-100 dark:border-gray-800"
              :data-test="`lsp-global-${entry.language}`">
              <td class="py-1 pr-2 font-mono dark:text-gray-300">{{ entry.language }}</td>
              <td class="py-1 pr-2 font-mono dark:text-gray-300">{{ entry.command.join(' ') }}</td>
              <td class="py-1 pr-2 font-mono dark:text-gray-300">{{ entry.extensions.join(' ') }}</td>
              <td class="py-1 pr-2 text-gray-400 dark:text-gray-500">{{ entry.source }}</td>
              <td class="py-1">
                <span :class="entry.installed ? 'text-emerald-500' : 'text-gray-400 dark:text-gray-500'">
                  {{ entry.installed ? `● ${t('lspConfig.installed')}` : `○ ${t('lspConfig.notInstalled')}` }}
                </span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- Project layer: editable / uploadable. -->
    <section class="flex flex-col gap-2 rounded-lg border border-gray-100 dark:border-gray-800 p-3">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <span class="text-sm font-semibold text-gray-700 dark:text-gray-200">
          {{ t('lspConfig.project') }}
        </span>
        <div class="flex flex-wrap gap-2">
          <Button
            :label="t('lspConfig.add')"
            icon="pi pi-plus"
            size="small"
            text
            data-test="lsp-add"
            @click="addRow" />
          <Button
            :label="t('lspConfig.upload')"
            icon="pi pi-upload"
            size="small"
            text
            data-test="lsp-upload"
            @click="uploadInput?.click()" />
          <input
            ref="uploadInput"
            type="file"
            accept=".json,application/json"
            class="hidden"
            data-test="lsp-upload-input"
            @change="onUpload" />
          <Button
            :label="t('lspConfig.save')"
            icon="pi pi-save"
            size="small"
            :loading="saving"
            data-test="lsp-save"
            @click="save" />
        </div>
      </div>
      <small class="text-xs text-gray-400 dark:text-gray-500">{{ t('lspConfig.projectHint') }}</small>

      <p
        v-if="!rows.length"
        class="m-0 text-xs text-gray-400 dark:text-gray-500"
        data-test="lsp-project-empty">
        {{ t('lspConfig.empty') }}
      </p>

      <div
        v-for="(row, index) in rows"
        :key="`row-${index}`"
        class="flex flex-col gap-1 rounded border border-gray-100 p-2 dark:border-gray-800"
        data-test="lsp-project-row">
        <div class="flex flex-wrap items-center gap-2">
          <InputText
            v-model="row.language"
            :placeholder="t('lspConfig.languagePlaceholder')"
            class="w-36 font-mono text-xs"
            data-test="lsp-row-language" />
          <InputText
            v-model="row.commandText"
            :placeholder="t('lspConfig.commandPlaceholder')"
            class="flex-1 font-mono text-xs"
            data-test="lsp-row-command" />
          <Button
            icon="pi pi-bolt"
            size="small"
            text
            severity="secondary"
            :aria-label="t('lspConfig.test')"
            data-test="lsp-row-test"
            @click="runTest(row)" />
          <Button
            icon="pi pi-trash"
            size="small"
            text
            severity="danger"
            :aria-label="t('lspConfig.delete')"
            data-test="lsp-row-delete"
            @click="removeRow(row)" />
        </div>
        <div class="flex flex-wrap items-center gap-2">
          <InputText
            v-model="row.extensionsText"
            :placeholder="t('lspConfig.extensionsPlaceholder')"
            class="w-48 font-mono text-xs"
            data-test="lsp-row-extensions" />
          <InputText
            v-model="row.languageId"
            :placeholder="t('lspConfig.languageIdPlaceholder')"
            class="w-36 font-mono text-xs"
            data-test="lsp-row-language-id" />
          <span
            v-if="resultFor(row.language)"
            class="text-xs"
            :class="resultFor(row.language)?.ok ? 'text-emerald-500' : 'text-amber-500'"
            :data-test="`lsp-result-${index}`">
            {{ resultFor(row.language)?.message }}
          </span>
        </div>
      </div>

      <p
        v-if="errors.length"
        class="m-0 whitespace-pre-wrap text-xs text-amber-600 dark:text-amber-400"
        data-test="lsp-project-errors">
        {{ errors.join('\n') }}
      </p>
    </section>
  </div>
</template>

<script lang="ts" setup>
import { computed, onMounted, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import messages from '@/i18n/locales/components/LspConfigSection.json';
// Explicit specifiers keep the component testable under bare Vitest (the
// Nuxt auto-import injection is compile-time only); the rule's own exception
// is used here rather than relying on the global module config.
/* eslint-disable @typescript-eslint/no-restricted-imports */
import {
  deleteLspLanguage,
  readLspConfig,
  testLspServer,
  uploadLspProject,
  writeLspProject,
  type LspConfigPayload,
  type LspProjectServer,
  type LspServerEntry,
  type LspTestResult
} from '@/composables/lspConfig';
import { toastError, toastSuccess } from '@/composables/toast';
/* eslint-enable @typescript-eslint/no-restricted-imports */
import { logUtil } from '~/utils/log';

interface ProjectRow {
  language: string;
  commandText: string;
  extensionsText: string;
  languageId: string;
}

const { t } = useI18n({ useScope: 'local', messages });
const route = useRoute();
const sessionId = useSessionContext() ?? computed(() => String(route.params.sid ?? ''));

const loading = ref(false);
const saving = ref(false);
const error = ref('');
const root = ref('');
const globalServers = ref<LspServerEntry[]>([]);
const rows = ref<ProjectRow[]>([]);
const errors = ref<string[]>([]);
const results = ref<Record<string, LspTestResult>>({});
const uploadInput = ref<HTMLInputElement | null>(null);

const resultFor = (language: string): LspTestResult | undefined => (language ? results.value[language] : undefined);

function toRows(payload: LspConfigPayload): ProjectRow[] {
  return Object.entries(payload.project?.servers ?? {}).map(([language, spec]) => ({
    language,
    commandText: (spec.command ?? []).join(' '),
    extensionsText: (spec.extensions ?? []).join(' '),
    languageId: spec.language_id ?? language
  }));
}

function apply(payload: LspConfigPayload): void {
  root.value = payload.root;
  // The global table is the read-only reference (builtin + skill); project
  // entries live in the editable table below it.
  globalServers.value = (payload.servers ?? []).filter(entry => entry.source !== 'project');
  rows.value = toRows(payload);
  errors.value = payload.errors ?? [];
}

async function load(): Promise<void> {
  if (!sessionId.value) return;
  loading.value = true;
  error.value = '';
  try {
    apply(await readLspConfig(sessionId.value));
  } catch (cause) {
    logUtil.e('[LspConfigSection] load failed', cause);
    error.value = t('lspConfig.loadFailed');
  } finally {
    loading.value = false;
  }
}

function addRow(): void {
  rows.value.push({ language: '', commandText: '', extensionsText: '', languageId: '' });
}

function splitWords(text: string): string[] {
  return text.trim().split(/\s+/).filter(Boolean);
}

function splitExtensions(text: string): string[] {
  return text
    .split(/[\s,]+/)
    .map(item => item.trim())
    .filter(Boolean);
}

function buildPayload(): { servers: Record<string, LspProjectServer>; enable: string[] } {
  const servers: Record<string, LspProjectServer> = {};
  const enable: string[] = [];
  for (const row of rows.value) {
    const language = row.language.trim();
    if (!language) continue;
    servers[language] = {
      command: splitWords(row.commandText),
      extensions: splitExtensions(row.extensionsText),
      language_id: row.languageId.trim() || language
    };
    enable.push(language);
  }
  return { servers, enable };
}

async function save(): Promise<void> {
  if (!sessionId.value) return;
  saving.value = true;
  try {
    const result = await writeLspProject(sessionId.value, buildPayload());
    if (!result.success) {
      toastError(t('lspConfig.saveFailed'), result.message);
      return;
    }
    toastSuccess(t('lspConfig.saved'));
    await load();
  } catch (cause) {
    logUtil.e('[LspConfigSection] save failed', cause);
    toastError(t('lspConfig.saveFailed'));
  } finally {
    saving.value = false;
  }
}

async function removeRow(row: ProjectRow): Promise<void> {
  if (!sessionId.value) return;
  const language = row.language.trim();
  if (!language) {
    rows.value = rows.value.filter(item => item !== row);
    return;
  }
  const result = await deleteLspLanguage(sessionId.value, language);
  if (!result.success) {
    toastError(t('lspConfig.saveFailed'), result.message);
    return;
  }
  toastSuccess(t('lspConfig.deleted'));
  await load();
}

async function runTest(row: ProjectRow): Promise<void> {
  if (!sessionId.value) return;
  const language = row.language.trim();
  if (!language) return;
  try {
    const result = await testLspServer(sessionId.value, language);
    results.value = { ...results.value, [language]: result };
    if (result.ok) toastSuccess(t('lspConfig.testOk'), result.message);
    else toastError(t('lspConfig.testFailed'), result.message);
  } catch (cause) {
    logUtil.e('[LspConfigSection] test failed', cause);
    toastError(t('lspConfig.testFailed'));
  }
}

async function onUpload(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  input.value = '';
  if (!file || !sessionId.value) return;
  try {
    const content = await file.text();
    const result = await uploadLspProject(sessionId.value, content);
    if (!result.success) {
      toastError(t('lspConfig.saveFailed'), result.message);
      return;
    }
    toastSuccess(t('lspConfig.uploaded'));
    await load();
  } catch (cause) {
    logUtil.e('[LspConfigSection] upload failed', cause);
    toastError(t('lspConfig.saveFailed'));
  }
}

onMounted(load);
</script>
