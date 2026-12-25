<template>
  <!-- Right-sidebar tab body: mounted and unmounted with its tab, which drives
       loadContent / onHide; the sidebar owns the tab label and its close button. -->
  <div class="flex flex-col gap-3 h-full min-h-0 overflow-auto p-4 min-w-0">
    <!-- Loading skeleton: tab strip + a form-shaped body, so the panel does
         not open as a lone spinner. -->
    <div
      v-if="loading"
      class="flex flex-col gap-2 p-2"
      data-test="config-skeleton">
      <div class="flex gap-2">
        <Skeleton
          v-for="n in 5"
          :key="n"
          width="5rem"
          height="2.2rem" />
      </div>
      <div class="flex flex-col gap-3">
        <Skeleton
          width="30%"
          height="1rem" />
        <Skeleton
          v-for="n in 3"
          :key="n"
          height="3rem"
          border-radius="0.5rem" />
      </div>
    </div>
    <template v-else>
      <TabView
        v-model:activeIndex="activeTab"
        class="flex-1 min-h-0">
        <TabPanel
          value="background"
          :header="t('config.background.title')">
          <div class="flex flex-col gap-5">
            <!-- Background image: shown in both light/dark themes; the slider below controls the themed overlay (light=white / dark=black) -->
            <div class="flex items-center justify-between gap-3">
              <p class="m-0 text-xs font-medium text-gray-500 dark:text-gray-400">
                {{ t('config.background.bothThemes') }}
              </p>
              <Button
                v-if="backgroundUrl"
                :label="t('config.background.clear')"
                icon="pi pi-times"
                severity="secondary"
                size="small"
                @click="backgroundUrl = ''" />
            </div>

            <!-- Background preview: displayed at the window's aspect ratio; scrolls inside the container when the browser window is too short; a themed overlay is stacked on top to preview the slider effect in real time -->
            <div
              v-if="backgroundUrl"
              class="relative w-full rounded-lg border border-solid border-gray-300 dark:border-gray-700 overflow-y-auto"
              :style="{ aspectRatio: String(backgroundAspect), maxHeight: '60vh' }">
              <img
                :src="backgroundUrl"
                alt="chat background"
                class="w-full h-full object-cover" />
              <div
                class="absolute inset-0 pointer-events-none"
                :style="backgroundPreviewOverlayStyle" />
            </div>
            <div
              v-else
              class="w-full rounded-lg border border-dashed border-gray-300 dark:border-gray-600 flex items-center justify-center text-gray-400 dark:text-gray-500"
              :style="{ aspectRatio: String(backgroundAspect), maxHeight: '30vh' }">
              <i class="pi pi-image mr-2" />
              <span class="text-sm">{{ t('config.background.title') }}</span>
            </div>

            <div class="flex items-center gap-3">
              <FileUpload
                mode="basic"
                :choose-label="t('config.background.upload')"
                accept="image/*"
                customUpload
                :auto="false"
                @select="onBackgroundSelect">
                <!-- filelabel shows the browser-native "No file chosen" when no file is selected by default;
                       replaced with localized text: file selected → show the file name; background already set → prompt that a background exists; otherwise → prompt to choose an image -->
                <template #filelabel="{ files }">
                  <span class="text-xs text-gray-400 dark:text-gray-500">
                    {{ fileLabelText(Array.isArray(files) ? files : []) }}
                  </span>
                </template>
              </FileUpload>
            </div>

            <!-- Overlay opacity: light theme=white overlay / dark theme=black overlay; the further left, the clearer the photo; the further right, the more it fades until fully covered by pure white/black -->
            <div
              v-if="backgroundUrl"
              class="flex flex-col gap-2">
              <label class="text-sm font-medium text-[#111827] dark:text-[#E5E7EB]">
                {{ t('config.background.opacity') }}
                <span class="ml-1 text-xs text-gray-400 dark:text-gray-500">({{ backgroundOpacityValue }})</span>
              </label>
              <Slider
                v-model="backgroundOpacityValue"
                :min="0"
                :max="100"
                :step="5"
                class="w-full" />
              <p class="m-0 text-xs text-gray-400 dark:text-gray-500">
                {{ t('config.background.opacityHint') }}
              </p>
            </div>
          </div>
        </TabPanel>

        <!-- Env config tab: reads/edits the project root .env, grouped by prefix; only existing keys can be modified.
               Loading is driven by the setup-scoped watch below (@show runs in an event context where
               getCurrentInstance() is null, so Nuxt useFetch never actually sends the request) -->
        <TabPanel
          value="env"
          :header="t('config.tabs.env')">
          <div class="flex flex-col gap-4">
            <p class="m-0 text-xs font-medium text-gray-500 dark:text-gray-400">
              {{ t('config.env.restartHint') }}
            </p>

            <!-- TAVILY_/SEARXNG_ keys are withheld from this tab by the backend:
                 keep a permanent pointer to the one editing surface instead of
                 waiting for empty groups that can never appear here. -->
            <div
              class="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-solid border-sky-100 bg-sky-50/60 px-3 py-2 dark:border-sky-900/50 dark:bg-sky-950/30"
              data-test="config-search-provider-hint">
              <p class="m-0 text-xs leading-relaxed text-sky-800 dark:text-sky-300">
                {{ t('config.env.searchConfigHint') }}
              </p>
              <Button
                :label="t('config.env.openWebSearchPanel')"
                icon="pi pi-arrow-right"
                size="small"
                text
                data-test="config-open-web-search"
                @click="openWebSearchPanel" />
            </div>

            <!-- Optional code-intel embedder: OFF until the operator downloads it here. -->
            <div
              class="flex flex-col gap-2 rounded-lg border border-gray-100 dark:border-gray-800 p-3"
              data-test="code-embedder">
              <div class="flex flex-wrap items-start justify-between gap-3">
                <div class="min-w-0">
                  <p class="m-0 text-sm font-semibold text-gray-700 dark:text-gray-200">
                    {{ t('config.codeEmbedder.title') }}
                  </p>
                  <p class="m-0 mt-1 text-xs text-gray-500 dark:text-gray-400">
                    {{ t('config.codeEmbedder.hint') }}
                  </p>
                  <p class="m-0 mt-1 text-xs text-gray-400 dark:text-gray-500">
                    {{ codeEmbedder?.profile ?? 'jina-embeddings-v2-base-code' }} ·
                    {{ formatCodeEmbedderSize(codeEmbedder?.size_bytes ?? 641517466) }} ·
                    {{ codeEmbedder?.license ?? 'Apache-2.0' }}
                  </p>
                </div>
                <div class="flex items-center gap-2">
                  <Button
                    v-if="codeEmbedder?.enabled"
                    :label="t('config.codeEmbedder.disable')"
                    size="small"
                    severity="secondary"
                    text
                    :loading="codeEmbedderBusy"
                    v-debounce:click.500="onCodeEmbedderAction" />
                  <Button
                    v-else
                    :label="
                      codeEmbedder?.state === 'downloading'
                        ? t('config.codeEmbedder.downloading')
                        : codeEmbedder?.files_ready
                          ? t('config.codeEmbedder.enable')
                          : t('config.codeEmbedder.download')
                    "
                    icon="pi pi-download"
                    size="small"
                    :loading="codeEmbedderBusy || codeEmbedder?.state === 'downloading'"
                    :disabled="codeEmbedder?.state === 'downloading'"
                    v-debounce:click.500="onCodeEmbedderAction" />
                </div>
              </div>
              <div
                v-if="codeEmbedder?.state === 'downloading'"
                class="flex flex-col gap-1">
                <div class="h-1.5 w-full overflow-hidden rounded-full bg-gray-200 dark:bg-gray-700">
                  <div
                    class="h-full rounded-full bg-sky-500 transition-[width] duration-300"
                    :style="{ width: `${codeEmbedder?.percent ?? 0}%` }" />
                </div>
                <p class="m-0 text-[11px] text-gray-400 dark:text-gray-500">
                  {{ codeEmbedder?.percent ?? 0 }}% ·
                  {{ formatCodeEmbedderSize(codeEmbedder?.downloaded_bytes ?? 0) }} /
                  {{ formatCodeEmbedderSize(codeEmbedder?.total_bytes ?? 0) }}
                </p>
              </div>
              <p
                v-if="codeEmbedderError"
                class="m-0 text-xs text-red-600 dark:text-red-400">
                {{ codeEmbedderError }}
              </p>
              <p
                v-else-if="codeEmbedder?.state === 'error'"
                class="m-0 text-xs text-red-600 dark:text-red-400">
                {{ codeEmbedder.error }}
              </p>
              <p
                v-else-if="codeEmbedder?.enabled"
                class="m-0 text-xs text-emerald-600 dark:text-emerald-400">
                {{ t('config.codeEmbedder.enabled') }}
              </p>
              <p
                v-else-if="codeEmbedder?.files_ready"
                class="m-0 text-xs text-amber-600 dark:text-amber-400">
                {{ t('config.codeEmbedder.downloaded') }}
              </p>
            </div>

            <div
              v-if="envLoadError"
              class="flex">
              <p class="m-0 text-sm text-red-600 dark:text-red-400">{{ envLoadError }}</p>
            </div>

            <template v-else-if="modelTabGroups.length === 0">
              <p class="m-0 text-sm text-gray-400 dark:text-gray-500">{{ t('config.env.noModelGroups') }}</p>
            </template>

            <template v-else>
              <!-- Why three independently configurable families exist: the
                   heterogeneous-judge guidance, shown once above the cards. -->
              <p
                class="m-0 rounded-lg border border-solid border-sky-100 bg-sky-50/60 px-3 py-2 text-[11px] leading-relaxed text-sky-800 dark:border-sky-900/50 dark:bg-sky-950/30 dark:text-sky-300"
                data-test="heterogeneous-judge-hint">
                {{ t('config.llm.heterogeneousJudge') }}
              </p>
              <template
                v-for="group in modelTabGroups"
                :key="group.name">
                <!-- Model groups: profile manager (list + parameters + save/apply);
                       any remaining plain network group stays a key/value card.
                       LANGSMITH, SHERRY_BROWSER and `other` moved to App Config. -->
                <LlmModelManager
                  v-if="group.kind !== 'plain' && group.name !== 'other'"
                  :group="group.name"
                  :keys="group.entries.map(e => e.key)"
                  :values="groupValues[group.name] ?? {}"
                  :configured-secrets="configuredSecrets[group.name] ?? {}"
                  :group-title="groupTitle(group.name)"
                  :download-group="downloadGroupFor(group.name)"
                  :role-model="roleEffective[group.name] ?? null"
                  @apply="payload => applyModelProfile(group.name, payload)" />
                <div
                  v-else
                  class="flex flex-col gap-2 rounded-lg border border-gray-100 dark:border-gray-800 p-3"
                  :data-test="`env-group-${group.name}`">
                  <p class="m-0 text-xs font-semibold text-gray-500 dark:text-gray-400">
                    {{ group.name }}
                  </p>
                  <div
                    v-for="entry in group.entries"
                    :key="entry.key"
                    class="flex flex-col gap-1">
                    <span class="text-xs text-gray-500 dark:text-gray-400">{{ entry.key }}</span>
                    <InputText
                      v-model="entry.value"
                      :class="entry.value !== originalEnvValues[entry.key] ? 'border-amber-400' : ''"
                      class="w-full font-mono text-xs"
                      autocomplete="off"
                      spellcheck="false" />
                  </div>
                  <!-- Non-model keys save on their own (the model groups carry
                         their own Save/Apply inside the panel). -->
                  <div class="mt-1 flex justify-start">
                    <Button
                      :label="t('config.save')"
                      icon="pi pi-save"
                      size="small"
                      :loading="saving"
                      :disabled="!envHasChanges"
                      v-debounce:click.500="handleSave" />
                  </div>
                </div>
              </template>
            </template>

            <!-- Optional CUDA pack (packing-plan E1): Tauri desktop only, and
                 only where the shell detected an NVIDIA driver. -->
            <CudaPackCard />

            <!-- Learned structured-output fallbacks: read/clear only, so a
                 provider that later accepts the default strategy can be
                 retried without editing the persisted JSON by hand. -->
            <ModelCapsSection />
          </div>
        </TabPanel>

        <!-- Sherry config tab: reads/edits the project root sherry.jsonc (app-level settings
               split out of .env). Same lazy-load + snapshot/diff save flow as the env tab. -->
        <TabPanel
          value="sherry"
          :header="t('config.tabs.sherry')">
          <div class="flex flex-col gap-4">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <p class="m-0 text-xs font-medium text-gray-500 dark:text-gray-400">
                {{ t('config.sherry.restartHint') }}
              </p>
              <Button
                v-if="sherryEntries.length"
                :label="t('config.sherry.resetDefaults')"
                icon="pi pi-replay"
                size="small"
                text
                severity="secondary"
                :title="t('config.sherry.resetDefaultsHint')"
                :disabled="sherryAtDefaults"
                data-test="sherry-reset-defaults"
                @click="resetSherryDefaults" />
            </div>

            <div
              v-if="sherryLoadError || envLoadError"
              class="flex">
              <p class="m-0 text-sm text-red-600 dark:text-red-400">
                {{ sherryLoadError || envLoadError }}
              </p>
            </div>

            <template v-if="sherryEntries.length">
              <div
                v-for="entry in sherryEntries"
                :key="entry.key"
                class="flex flex-col gap-1"
                :data-test="`sherry-entry-${entry.key}`">
                <!-- A human label + one-line explanation per key: the raw key alone
                     told the reader nothing about what the setting does. -->
                <div class="flex flex-wrap items-baseline gap-x-2">
                  <span class="text-xs font-medium text-gray-700 dark:text-gray-200">
                    {{ sherryEntryLabel(entry.key) }}
                  </span>
                  <span class="font-mono text-[0.65rem] text-gray-400 dark:text-gray-500">{{ entry.key }}</span>
                </div>
                <span
                  v-if="sherryEntryHint(entry.key)"
                  class="text-[0.7rem] leading-snug text-gray-400 dark:text-gray-500">
                  {{ sherryEntryHint(entry.key) }}
                </span>
                <InputText
                  v-model="entry.value"
                  :class="entry.value !== originalSherryValues[entry.key] ? 'border-amber-400' : ''"
                  class="w-full font-mono text-xs"
                  autocomplete="off"
                  spellcheck="false" />
              </div>
            </template>

            <!-- Replay-gate allowlist: a LIST setting (outside the scalar
                 registry), so it owns its own read/write pair. -->
            <ReplayAllowlistEditor />

            <!-- Application settings that live outside sherry.jsonc: LANGSMITH
                 comes from .network, `other` is the .env catch-all. Each keeps
                 its own source writer through the env-group save path. -->
            <template v-if="appConfigGroups.length">
              <p class="m-0 text-xs font-medium text-gray-500 dark:text-gray-400">
                {{ t('config.sherry.movedHint') }}
              </p>
              <div
                v-for="group in appConfigGroups"
                :key="group.name"
                class="flex flex-col gap-2 rounded-lg border border-gray-100 dark:border-gray-800 p-3"
                :data-test="`app-config-group-${group.name}`">
                <p class="m-0 text-xs font-semibold text-gray-500 dark:text-gray-400">
                  {{ group.name }}
                </p>
                <div
                  v-for="entry in group.entries"
                  :key="entry.key"
                  class="flex flex-col gap-1">
                  <span class="text-xs text-gray-500 dark:text-gray-400">{{ entry.key }}</span>
                  <InputText
                    v-model="entry.value"
                    :class="entry.value !== originalEnvValues[entry.key] ? 'border-amber-400' : ''"
                    class="w-full font-mono text-xs"
                    autocomplete="off"
                    spellcheck="false" />
                </div>
                <div class="mt-1 flex justify-start">
                  <Button
                    :label="t('config.save')"
                    icon="pi pi-save"
                    size="small"
                    :loading="saving"
                    :disabled="!groupHasChanges(group)"
                    v-debounce:click.500="handleSave" />
                </div>
              </div>
            </template>
          </div>
        </TabPanel>

        <!-- Interface language: an app-wide (browser-profile) setting, so it sits
             with the other system settings instead of in the toolbar. Each tab
             below manages its own save path, so it is footer-less. -->
        <TabPanel
          value="i18n"
          :header="t('config.tabs.i18n')">
          <I18nPanel />
        </TabPanel>
        <!-- Shortcut bindings: rebindable chords for the composer and the global
             commands; saves on its own (no footer button). -->
        <TabPanel
          value="shortcuts"
          :header="t('config.tabs.shortcuts')">
          <ShortcutSettingsSection />
        </TabPanel>
        <!-- Live-stream safety: the master switch, the optional LLM review and
             the operator's keyword rules, all applied live. -->
        <TabPanel
          value="safetyFilter"
          :header="t('config.tabs.safetyFilter')">
          <SafetyFilterPanel />
        </TabPanel>
        <!-- Long-term memory limits moved into the Memory panel: managing the
             entries and configuring their caps belong on one surface. -->
        <!-- Desktop-only window behaviour (close-to-tray); it saves on its own. -->
        <TabPanel
          value="desktop"
          :header="t('config.tabs.desktop')">
          <DesktopSettingsSection />
        </TabPanel>
        <!-- LSP / code intelligence: the three declaration layers and the
             project-level lsp.json editor/upload (session-scoped). -->
        <TabPanel
          value="lsp"
          :header="t('config.tabs.lsp')">
          <LspConfigSection />
        </TabPanel>
      </TabView>
    </template>

    <!-- Footer: pinned to the panel's bottom-right (the tab body above it is what
         scrolls), and only the background / sherry tabs use it — every env item
         saves or applies on its own inside its own group card and the language
         list applies on click. (Role Config moved to the preset panel together with
         the persona presets; Token Budget became a session tab opened from the
         context ring, because the cap is per conversation; the memory limits
         moved into the Memory panel.)
         Keyed by the tab VALUE, not its index: every tab here owns its own save
         path, so there is no index to keep in sync when a tab is added or moved. -->
    <div
      v-if="!FOOTERLESS_TABS.includes(activeTabValue)"
      class="shrink-0 flex gap-2 justify-end">
      <Button
        :label="t('config.cancel')"
        icon="pi pi-times"
        severity="secondary"
        @click="onHide" />
      <Button
        :label="t('config.save')"
        icon="pi pi-check"
        :loading="saving"
        :disabled="!canSave"
        v-debounce:click.500="saveDialogSettings" />
    </div>

    <AvatarCropDialog
      v-model="cropVisible"
      :src="cropSource"
      :aspect-ratio="cropAspectRatio"
      :output-width="cropOutput.width"
      :output-height="cropOutput.height"
      :header="cropVisible ? cropTitle : ''"
      @cropped="onCropConfirmed" />
  </div>
</template>

<script lang="ts" setup>
import { ref, computed, watch, onMounted, onBeforeUnmount } from 'vue';
import { useI18n } from 'vue-i18n';
import messages from '@/i18n/locales/components/ConfigPanel.json';
import { storeToRefs } from 'pinia';
import AvatarCropDialog from './AvatarCropDialog.vue';
import type { ConfigSource, EnvGroup, ModelRoleEffective, SourcedEnvGroup } from '@/composables/env';
import type { CodeEmbedderStatus } from '@/composables/code-embedder';
import type { ModelDownloadUpdate } from '@/composables/model-downloads';
import { MAX_TOKEN_GUARD_KEYS, MIN_REQUIRED_MAX_TOKEN } from '@/constants/env';
import LlmModelManager from './LlmModelManager.vue';
import CudaPackCard from './CudaPackCard.vue';
import ModelCapsSection from './ModelCapsSection.vue';
import ReplayAllowlistEditor from './ReplayAllowlistEditor.vue';
import I18nPanel from './I18nPanel.vue';
import ShortcutSettingsSection from './ShortcutSettingsSection.vue';
import DesktopSettingsSection from './DesktopSettingsSection.vue';
import SafetyFilterPanel from './SafetyFilterPanel.vue';
import LspConfigSection from './LspConfigSection.vue';
import type { SherryEntry } from '@/composables/sherryConfig';
import { useChatBackgroundStore } from '~/stores/chat-background';
import { useRightSidebarStore } from '~/stores/right-sidebar';
import { logUtil } from '~/utils/log';

/** Global chat-area background singleton: setBackground updates the reactive state and persists it synchronously, taking effect immediately after save */
const chatBackgroundStore = useChatBackgroundStore();
const { backgroundOpacity } = storeToRefs(chatBackgroundStore);
const setBackground = chatBackgroundStore.setBackground;

/** The web-search settings live in their own right-sidebar tab; jump straight there from Model Config. */
const rightSidebar = useRightSidebarStore();
const openWebSearchPanel = (): void => {
  rightSidebar.openTab('webSearch');
};

const { t } = useI18n({ useScope: 'local', messages });

/** Localized headings for the two optional internal model families. */
const GROUP_TITLE_KEYS: Record<string, string> = {
  TASKFLOW_LLM: 'config.llm.groupTaskflow',
  COMPRESSION_LLM: 'config.llm.groupCompression',
  SUBAGENT_LLM: 'config.llm.groupSubagent'
};
const groupTitle = (name: string): string => (GROUP_TITLE_KEYS[name] ? t(GROUP_TITLE_KEYS[name]!) : name);

/**
 * Local-model prefetch family behind a group's built-in local entry. The two
 * internal families reuse the auxiliary GGUF and the per-role families reuse
 * the MAIN model's weights (no second download), so their download box reports
 * the family they actually load.
 */
const LOCAL_DOWNLOAD_GROUP: Record<string, string> = {
  TASKFLOW_LLM: 'AUXILIARY_LLM',
  COMPRESSION_LLM: 'AUXILIARY_LLM',
  SUBAGENT_LLM: 'MAIN_LLM'
};
const downloadGroupFor = (name: string): string => LOCAL_DOWNLOAD_GROUP[name] ?? name;

const emits = defineEmits<{ saved: [] }>();

/**
 * Tab order of the panel. The VALUE list is the single source of truth: the
 * PrimeVue TabView speaks indices, so `activeTab` maps one onto the other and
 * every behaviour below (footer, lazy loads, dirty state, reset) keys off the
 * value — adding or moving a tab can never silently re-target them.
 */
const TAB_ORDER = ['background', 'env', 'sherry', 'i18n', 'shortcuts', 'safetyFilter', 'desktop', 'lsp'] as const;
type ConfigTab = (typeof TAB_ORDER)[number];

/** Tabs that save on their own (no shared footer). */
const FOOTERLESS_TABS: readonly ConfigTab[] = ['env', 'i18n', 'shortcuts', 'safetyFilter', 'desktop', 'lsp'];

const activeTabValue = ref<ConfigTab>('background');
const activeTab = computed<number>({
  get: () => Math.max(0, TAB_ORDER.indexOf(activeTabValue.value)),
  set: index => {
    activeTabValue.value = TAB_ORDER[index] ?? 'background';
  }
});
const loading = ref(false);
const saving = ref(false);

// ── Env config state (three files, one panel) ────────────────
// The Model Config tab shows THREE sources merged — the model families from .models,
// the browser / tracing groups from .network, and what remains in .env (sandbox /
// gateway / login) — and every group carries its `source`, so a save writes each
// group back through ITS OWN endpoint. Snapshot taken once on load; edits modify
// entry.value in place, and on save the changes are diffed against the snapshot.
const envGroups = ref<SourcedEnvGroup[]>([]);
const originalEnvValues = ref<Record<string, string>>({});
const envLoadError = ref('');

/** Per-family effective judge/role model rows (the "inherits from" labels). */
const roleEffective = ref<Record<string, ModelRoleEffective>>({});

/** Refresh the effective-model map after a load or a successful write.
 *
 * Decoration only: a failed read (or a transport mock that lacks it) leaves
 * the previous map in place instead of surfacing an unhandled rejection.
 */
const refreshModelRoles = async (): Promise<void> => {
  try {
    const rows = await readModelRoles();
    const next: Record<string, ModelRoleEffective> = {};
    for (const row of rows) next[row.family] = row;
    roleEffective.value = next;
  } catch {
    /* keep the last known effective map */
  }
};

/** Whether the env config has already been loaded (avoids duplicate GETs) */
const envLoaded = ref(false);

// ── Optional code-intel embedder (code semantic search) ─────
// Off until the operator downloads it from this panel; the backend writes an
// opt-in marker only after the download completes. Progress arrives as
// `model_download_updated` WS frames; a REST snapshot covers opening the panel
// and a socket reconnect.
const codeEmbedder = ref<CodeEmbedderStatus | null>(null);
const codeEmbedderBusy = ref(false);
const codeEmbedderError = ref('');
/** Bumped by every pushed frame; a slower REST snapshot must not regress it. */
let codeEmbedderFrameSeq = 0;

/**
 * Human-readable model size (the status payload is bytes).
 * @param bytes
 * @returns The size in a locale-stable MiB/GiB string.
 */
function formatCodeEmbedderSize(bytes: number): string {
  return `${Math.round(bytes / (1024 * 1024))} MB`;
}

async function refreshCodeEmbedderStatus(): Promise<void> {
  const seqAtRequest = codeEmbedderFrameSeq;
  try {
    const status = await fetchCodeEmbedderStatus();
    if (seqAtRequest !== codeEmbedderFrameSeq) return;
    if (status) codeEmbedder.value = status;
    codeEmbedderError.value = '';
  } catch (e) {
    logUtil.e('[ConfigPanel] Failed to read code embedder status:', e);
    codeEmbedderError.value = t('config.codeEmbedder.loadError');
  }
}

function applyCodeEmbedderFrame(payload: unknown): void {
  const content = (payload as ModelDownloadUpdate<CodeEmbedderStatus> | null)?.content;
  if (content?.kind !== 'code_embedder' || !content.status) return;
  codeEmbedderFrameSeq += 1;
  codeEmbedder.value = content.status;
  codeEmbedderError.value = '';
}

function refreshCodeEmbedderOnConnect(): void {
  if (activeTabValue.value === 'env') void refreshCodeEmbedderStatus();
}

/** Download+enable, or disable an already-enabled code embedder. */
async function onCodeEmbedderAction(): Promise<void> {
  codeEmbedderBusy.value = true;
  codeEmbedderError.value = '';
  const seqAtRequest = codeEmbedderFrameSeq;
  try {
    const status = codeEmbedder.value?.enabled ? await disableCodeEmbedder() : await startCodeEmbedderDownload();
    if (status && seqAtRequest === codeEmbedderFrameSeq) codeEmbedder.value = status;
  } catch (e) {
    logUtil.e('[ConfigPanel] Code embedder action failed:', e);
    codeEmbedderError.value = t('config.codeEmbedder.actionError');
  } finally {
    codeEmbedderBusy.value = false;
  }
}

on('ws:model_download_updated', applyCodeEmbedderFrame);
on('ws:connected', refreshCodeEmbedderOnConnect);
onBeforeUnmount(() => {
  off('ws:model_download_updated', applyCodeEmbedderFrame);
  off('ws:connected', refreshCodeEmbedderOnConnect);
});

/** Computes whether the env config has changes (used for canSave and save decisions) */
const envHasChanges = computed(() =>
  envGroups.value.some(group => group.entries.some(entry => entry.value !== originalEnvValues.value[entry.key]))
);

// LANGSMITH + SHERRY_BROWSER (from .network) and the catch-all `other` (from
// .env) are application settings, not model settings: the App Config tab
// renders them, while the Model Config tab keeps only the model/network groups.
const MOVED_TO_APP_CONFIG = new Set(['LANGSMITH', 'SHERRY_BROWSER', 'other']);
const modelTabGroups = computed(() => envGroups.value.filter(group => !MOVED_TO_APP_CONFIG.has(group.name)));
const appConfigGroups = computed(() => envGroups.value.filter(group => MOVED_TO_APP_CONFIG.has(group.name)));
const groupHasChanges = (group: SourcedEnvGroup): boolean =>
  group.entries.some(entry => entry.value !== originalEnvValues.value[entry.key]);

// ── MAIN_LLM model profiles (the panel owns its own profile list) ──────────
const llmProfiles = useLlmProfilesStore();

/** Live config values per group (seed + active-inference input for the panels). */
const groupValues = computed<Record<string, Record<string, string>>>(() => {
  const all: Record<string, Record<string, string>> = {};
  for (const group of envGroups.value) {
    const values: Record<string, string> = {};
    for (const entry of group.entries) values[entry.key] = entry.value;
    all[group.name] = values;
  }
  return all;
});

/** Secret key → whether the backend stores a value (the value itself never arrives). */
const configuredSecrets = computed<Record<string, Record<string, boolean>>>(() => {
  const all: Record<string, Record<string, boolean>> = {};
  for (const group of envGroups.value) {
    const flags: Record<string, boolean> = {};
    for (const entry of group.entries) {
      if (entry.secret) flags[entry.key] = entry.configured === true;
    }
    all[group.name] = flags;
  }
  return all;
});

/**
 * Apply a model profile: write its MAIN_LLM_* parameters into .models through
 * the env tab's write path, then sync the tab's draft/snapshot so the diff stays
 * clean. The green dot follows only a SUCCESSFUL write.
 * @param groupName
 * @param payload
 * @param payload.id
 * @param payload.params
 */
const applyModelProfile = async (groupName: string, payload: { id: string; params: Record<string, string> }) => {
  // An empty secret means "keep the stored credential"; it must never be
  // written as an empty string. Non-empty typed keys are sent normally.
  const params: Record<string, string> = {};
  for (const [key, value] of Object.entries(payload.params)) {
    if (key.endsWith('_API_KEY') && !String(value ?? '').trim()) continue;
    params[key] = value;
  }
  const ok = await writeModelsConfig(params);
  if (!ok) {
    envLoadError.value = t('config.env.saveFailed');
    return;
  }
  envLoadError.value = '';
  const group = envGroups.value.find(g => g.name === groupName);
  for (const entry of group?.entries ?? []) {
    if (!(entry.key in params)) continue;
    if (entry.secret) {
      entry.value = '';
      entry.configured = true;
    } else {
      entry.value = params[entry.key]!;
    }
  }
  for (const [key, value] of Object.entries(params)) {
    originalEnvValues.value[key] = key.endsWith('_API_KEY') ? '' : value;
  }
  llmProfiles.setActive(groupName, payload.id);
  // The inherits-from labels follow the write that just landed.
  void refreshModelRoles();
};

/** Lazily loads the three config files when the env tab is opened */
const loadEnvConfig = async () => {
  if (envLoaded.value) return;
  envLoaded.value = true;
  envLoadError.value = '';
  try {
    const [models, network, env] = await Promise.all([readModelsConfig(), readNetworkConfig(), readEnvConfig()]);
    // The effective judge/role rows are decoration for the model cards — a
    // failed read must not block the tab.
    void refreshModelRoles();
    const tag = (groups: EnvGroup[], source: ConfigSource): SourcedEnvGroup[] => groups.map(g => ({ ...g, source }));
    const modelGroups = tag(models.groups || [], 'models');
    const networkGroups = tag(network.groups || [], 'network');
    const envOnly = tag(env.groups || [], 'env');
    // Canonical order: the model families, then the network groups, then what is
    // left in .env — whose catch-all "other" card stays LAST.
    const otherIndex = envOnly.findIndex(g => g.name === 'other');
    envGroups.value =
      otherIndex === -1
        ? [...modelGroups, ...networkGroups, ...envOnly]
        : [
            ...modelGroups,
            ...networkGroups,
            ...envOnly.slice(0, otherIndex),
            envOnly[otherIndex]!,
            ...envOnly.slice(otherIndex + 1)
          ];
    const snap: Record<string, string> = {};
    for (const g of envGroups.value) {
      for (const e of g.entries) snap[e.key] = e.value;
    }
    originalEnvValues.value = snap;
  } catch (e) {
    logUtil.e('[ConfigPanel] Failed to load config:', e);
    envLoadError.value = t('config.env.loadError');
    envLoaded.value = false;
  }
};

/**
 * Writes the diff back to each file's own endpoint.
 * @returns True on success (the caller keeps its own error surface).
 */
const persistEnvChanges = async (): Promise<boolean> => {
  const perSource: Record<ConfigSource, Record<string, string>> = { models: {}, network: {}, env: {} };
  for (const g of envGroups.value) {
    for (const e of g.entries) {
      if (e.value !== originalEnvValues.value[e.key]) perSource[g.source][e.key] = e.value;
    }
  }
  const changedSources = (Object.keys(perSource) as ConfigSource[]).filter(
    source => Object.keys(perSource[source]).length > 0
  );
  if (changedSources.length === 0) return true;

  // MAX_TOKEN guard: pre-validate before the PUT so a sub-200K value is rejected
  // in the dialog (the backend write_models_config enforces the same floor).
  for (const source of changedSources) {
    for (const [key, value] of Object.entries(perSource[source])) {
      if ((MAX_TOKEN_GUARD_KEYS as readonly string[]).includes(key)) {
        const num = parseInt(value, 10);
        if (Number.isNaN(num) || num < MIN_REQUIRED_MAX_TOKEN) {
          envLoadError.value = t('config.env.maxTokenError', { key });
          return false;
        }
      }
    }
  }

  const writers: Record<ConfigSource, (changes: Record<string, string>) => Promise<boolean>> = {
    models: writeModelsConfig,
    network: writeNetworkConfig,
    env: writeEnvConfig
  };
  for (const source of changedSources) {
    const ok = await writers[source](perSource[source]);
    if (!ok) return false;
  }
  // Sync the snapshot to serve as the baseline for the next diff. A secret the
  // user just typed is dropped from memory/snapshot: .models now holds it and
  // the field returns to its write-only "configured" state.
  for (const g of envGroups.value) {
    for (const e of g.entries) {
      if (e.secret) {
        if (e.value.trim()) e.configured = true;
        e.value = '';
      }
      originalEnvValues.value[e.key] = e.value;
    }
  }
  void refreshModelRoles();
  return true;
};

/** Resets the env tab every time the dialog hides (cancel or save): reloads on next open */
const resetEnvState = () => {
  envGroups.value = [];
  originalEnvValues.value = {};
  envLoadError.value = '';
  envLoaded.value = false;
};

// ── Sherry config state (sherry.jsonc) ───────────────────────
// Mirrors the env tab: snapshot taken once on load; edits directly modify
// entry.value inside sherryEntries; on save the changes are diffed against
// the snapshot and PUT to /sherry-config (backend coerces types).
const sherryEntries = ref<SherryEntry[]>([]);
const originalSherryValues = ref<Record<string, string>>({});
const sherryLoadError = ref('');
const sherryLoaded = ref(false);

const sherryHasChanges = computed(() =>
  sherryEntries.value.some(entry => entry.value !== originalSherryValues.value[entry.key])
);

/**
 * Human label/hint slugs for the sherry.jsonc keys the panel shows.
 *
 * Keyed by the dotted registry key; an UNKNOWN key (added by a later release)
 * still renders — its raw key becomes the label and it simply has no hint — so
 * the panel never hides a setting it does not know about yet.
 */
const SHERRY_ENTRY_SLUGS: Record<string, string> = {
  TOOL_CALL_TIMEOUT_MINUTES: 'toolCallTimeout',
  TOKEN_BUDGET_DEFAULT_CAP: 'tokenBudgetDefaultCap',
  TOKEN_BUDGET_USD_ENABLED: 'tokenBudgetUsdEnabled',
  LOG_LEVEL: 'logLevel',
  project_dir: 'projectDir',
  WORKSPACE_TEMPLATE_LANG: 'workspaceTemplateLang',
  'heartbeat.enabled': 'heartbeatEnabled',
  'curator.enabled': 'curatorEnabled',
  'curator.interval_hours': 'curatorIntervalHours',
  'curator.min_idle_hours': 'curatorMinIdleHours',
  'curator.stale_after_days': 'curatorStaleAfterDays',
  'curator.archive_after_days': 'curatorArchiveAfterDays',
  'curator.consolidate': 'curatorConsolidate',
  'curator.prune_builtins': 'curatorPruneBuiltins',
  'hooks.enabled': 'hooksEnabled',
  'browser.debug_capture': 'browserDebugCapture'
};

/**
 * Localized label of one App Config entry.
 * @param key Dotted sherry.jsonc key.
 */
const sherryEntryLabel = (key: string): string => {
  const slug = SHERRY_ENTRY_SLUGS[key];
  return slug ? t(`config.sherry.entries.${slug}.label`) : key;
};

/**
 * Localized one-line explanation of one App Config entry ('' when unknown).
 * @param key Dotted sherry.jsonc key.
 */
const sherryEntryHint = (key: string): string => {
  const slug = SHERRY_ENTRY_SLUGS[key];
  return slug ? t(`config.sherry.entries.${slug}.hint`) : '';
};

/** Whether every entry already shows its registry default (the reset is a no-op). */
const sherryAtDefaults = computed(() =>
  sherryEntries.value.every(entry => entry.default === undefined || entry.value === entry.default)
);

/** Fill the form with the registry defaults; the footer's Save still writes them. */
const resetSherryDefaults = (): void => {
  for (const entry of sherryEntries.value) {
    if (entry.default !== undefined) entry.value = entry.default;
  }
};

/** Lazily loads the sherry.jsonc config when the sherry tab is opened (backend GET /sherry-config) */
const loadSherryConfig = async () => {
  if (sherryLoaded.value) return;
  sherryLoaded.value = true;
  sherryLoadError.value = '';
  try {
    const payload = await readSherryConfig();
    sherryEntries.value = payload.entries || [];
    const snap: Record<string, string> = {};
    for (const e of sherryEntries.value) snap[e.key] = e.value;
    originalSherryValues.value = snap;
  } catch (e) {
    logUtil.e('[ConfigPanel] Failed to load sherry config:', e);
    sherryLoadError.value = t('config.sherry.loadError');
    sherryLoaded.value = false;
  }
};

/**
 * Writes sherry changes back to the backend (sherry.jsonc PUT).
 * @returns True on success (the caller keeps its own error surface).
 */
const persistSherryChanges = async (): Promise<boolean> => {
  const changes: Record<string, string> = {};
  for (const e of sherryEntries.value) {
    if (e.value !== originalSherryValues.value[e.key]) changes[e.key] = e.value;
  }
  if (Object.keys(changes).length === 0) return true;
  const ok = await writeSherryConfig(changes);
  if (ok) {
    // Sync the snapshot to serve as the baseline for the next diff
    for (const e of sherryEntries.value) originalSherryValues.value[e.key] = e.value;
  }
  return ok;
};

/** Resets the sherry tab every time the dialog hides (cancel or save): reloads on next open */
const resetSherryState = () => {
  sherryEntries.value = [];
  originalSherryValues.value = {};
  sherryLoadError.value = '';
  sherryLoaded.value = false;
};

// ── Env config load trigger (setup scope) ──────────────
// The env tab is watched in setup scope. A PrimeVue TabPanel
// @show callback runs outside setup, where getCurrentInstance() is null and
// Nuxt useFetch(server:true) never issues GET /env in SPA mode; the fallback
// then renders a misleading "No .env file found".
watch(
  activeTabValue,
  tab => {
    if (tab === 'env') {
      void loadEnvConfig();
      void refreshCodeEmbedderStatus();
    }
    if (tab === 'sherry') {
      void loadEnvConfig();
      void loadSherryConfig();
    }
  },
  // The panel mounts on the first tab, so no immediate trigger is needed; resetEnvState already resets envLoaded on unmount
  { flush: 'post' }
);

/**
 * Reads an uploaded image file as a base64 data URL
 * @returns The data URL, or null when the file cannot be read
 * @param file
 */
const readFileAsDataUrl = (file: File): Promise<string> =>
  new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(typeof reader.result === 'string' ? reader.result : '');
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  });

/**
 * Footer save availability. The footer is hidden on the env tab (every item
 * there saves/applies on its own), so only the background / sherry tabs reach this.
 */
const canSave = computed(() => {
  if (loading.value || saving.value) return false;
  // Sherry config: saveable only when there are changes.
  if (activeTabValue.value === 'sherry') return sherryHasChanges.value;
  // Background: nothing extra to validate.
  return true;
});

// ── Image crop handling (background only; the role avatars moved to the preset panel) ──
// After an image is selected, the crop dialog opens; the background is cropped and
// output at the **actual aspect ratio of the current chat window/screen** so it fits
// any ratio (16:9, 16:10, 3:2, 21:9…); since rendering uses `background-size: cover`,
// edges get cut off under cover unless the crop ratio == the window ratio.
// The ratio/size are **snapshotted** once at the moment the dialog opens (avoids the crop box jumping while the window is being dragged).
const cropVisible = ref(false);
const cropSource = ref('');

/** Crop box aspect ratio and output size (snapshotted when the crop box opens) */
const cropAspectRatio = ref(1);
const cropOutput = ref({ width: 512, height: 512 });

/**
 * Background crop size: generated from the current window's physical pixels (aspect ratio == chat window aspect ratio).
 * @returns The crop dimensions for the current window.
 * Based on the window's real physical resolution (logical width/height × devicePixelRatio) so any screen gets a sharp full fill.
 */
const getBackgroundCrop = () => {
  const dpr = (typeof window !== 'undefined' && window.devicePixelRatio) || 1;
  const innerW = (typeof window !== 'undefined' && window.innerWidth) || 1920;
  const innerH = (typeof window !== 'undefined' && window.innerHeight) || 1080;
  const w = Math.max(512, Math.round(innerW * dpr));
  const h = Math.max(288, Math.round(innerH * dpr));
  return { width: w, height: h };
};
/** Crop dialog title */
const cropTitle = computed(() => t('config.background.cropTitle'));

const openCrop = async (file: File) => {
  try {
    // Snapshot the crop ratio/output size when the dialog opens: background adapts to the current window ratio
    const { width, height } = getBackgroundCrop();
    cropAspectRatio.value = width / height;
    cropOutput.value = { width, height };
    cropSource.value = await readFileAsDataUrl(file);
    cropVisible.value = true;
  } catch (e) {
    logUtil.e('[ConfigPanel] Image read failed:', e);
  }
};

const onCropConfirmed = (dataUrl: string) => {
  backgroundUrl.value = dataUrl;
  cropVisible.value = false;
};

// ── Background settings state ────────────────────────────────
// The chat-area background image is saved locally on the frontend only: written to the single global row in Dexie (GLOBAL_SESSION_KEY),
// for the main chat page to read and render under light/dark themes (photo + themed overlay).
const backgroundUrl = ref('');
const originalBackgroundUrl = ref('');
/** Overlay opacity (0-100 integer, light=white / dark=black). Local edit state: snapshotted from the singleton when the dialog opens, written back on save */
const backgroundOpacityValue = ref(0);

const colorMode = useColorMode();

/**
 * Preview overlay style: identical to the real chat-area overlay — light=white / dark=black, with opacity tracking the slider in real time,
 * letting users see the true effect of "dragging the slider fades the photo to white/black" right on the preview image.
 */
const backgroundPreviewOverlayStyle = computed(() => {
  const overlayColor = colorMode.value === 'light' ? '#ffffff' : '#000000';
  return {
    backgroundColor: overlayColor,
    opacity: (backgroundOpacityValue.value || 0) / 100
  };
});

/** Reactive window size (window is not reactive, so a ref + resize listener drives the placeholder box's aspect ratio to follow window changes) */
const windowSize = ref(getWindowSize());
function getWindowSize() {
  if (typeof window === 'undefined') return { width: 1920, height: 1080 };
  return { width: window.innerWidth, height: window.innerHeight };
}
function onWindowResize() {
  windowSize.value = getWindowSize();
}
onMounted(() => window.addEventListener('resize', onWindowResize));
onBeforeUnmount(() => window.removeEventListener('resize', onWindowResize));

/** Empty-state background placeholder box aspect ratio == current window aspect ratio (matches the crop preview for an intuitive look at the chat background ratio) */
const backgroundAspect = computed(() => {
  const innerW = windowSize.value.width;
  const innerH = windowSize.value.height;
  return Number((innerW / innerH).toFixed(4));
});

/**
 * Opens the crop dialog after a background image is selected; only the cropped result becomes the background
 * @param event
 * @param event.files
 */
const onBackgroundSelect = (event: { files: File[] }) => {
  const file = event.files?.[0];
  if (!file) return;
  void openCrop(file);
};

/**
 * Localized label for the background FileUpload (`#filelabel` slot, replacing the browser-native "No file chosen"):
 * @returns The label for the active locale.
 * file selected → show the file name; background already set → prompt that a background exists; otherwise → prompt to upload a new background.
 * @param files
 */
const fileLabelText = (files: File[]): string => {
  if (files.length > 0) return files[0]?.name ?? '';
  if (backgroundUrl.value) return t('config.background.current');
  return t('config.background.noFileChosen');
};

const loadContent = async () => {
  loading.value = true;
  try {
    // Read the global background config from local Dexie (falls back to empty string + opacity 0 when unset)
    const bgConfig = (await readBackgroundConfig()) ?? { backgroundUrl: '', backgroundOpacity: 0 };
    backgroundUrl.value = bgConfig.backgroundUrl;
    originalBackgroundUrl.value = bgConfig.backgroundUrl;
    backgroundOpacityValue.value = bgConfig.backgroundOpacity;
  } catch (e) {
    logUtil.e('[ConfigPanel] Failed to load content:', e);
  } finally {
    loading.value = false;
  }
};

/**
 * Env tab, non-model group (``other``): write the diffed ``.env`` changes.
 * The model groups carry their own Save/Apply inside the panel, so the env tab
 * needs no footer button at all.
 */
const handleSave = async () => {
  if (loading.value || saving.value) return;
  saving.value = true;
  try {
    if (!envHasChanges.value) return;
    const ok = await persistEnvChanges();
    if (!ok) {
      // persistEnvChanges may already have set a specific validation error
      // (MAX_TOKEN guard); only fall back to the generic save-failed message.
      if (!envLoadError.value) envLoadError.value = t('config.env.saveFailed');
      return;
    }
    invalidateModelConfigCache();
    emits('saved');
  } catch (e) {
    logUtil.e('[ConfigPanel] Failed to save env config:', e);
  } finally {
    saving.value = false;
  }
};

const saveDialogSettings = async () => {
  if (loading.value || saving.value) return;
  saving.value = true;
  try {
    // Background image: only when changed, write to the local Dexie global row
    // (an empty string clears the background). setBackground updates the shared
    // singleton reactively, so the change takes effect without a refresh.
    const bgUrlChanged = backgroundUrl.value !== originalBackgroundUrl.value;
    const bgOpacityChanged = backgroundOpacityValue.value !== backgroundOpacity.value;
    if (bgUrlChanged || bgOpacityChanged) {
      await setBackground(backgroundUrl.value, backgroundOpacityValue.value);
      originalBackgroundUrl.value = backgroundUrl.value;
    }

    // Sherry config: same contract as the env tab — abort on save failure
    // without closing the dialog.
    if (activeTabValue.value === 'sherry' && sherryHasChanges.value) {
      const ok = await persistSherryChanges();
      if (!ok) {
        sherryLoadError.value = t('config.sherry.saveFailed');
        return;
      }
    }

    emits('saved');
  } catch (e) {
    logUtil.e('[ConfigPanel] Failed to save settings:', e);
  } finally {
    saving.value = false;
  }
};

const onHide = () => {
  activeTabValue.value = 'background';
  backgroundOpacityValue.value = backgroundOpacity.value;
  codeEmbedder.value = null;
  codeEmbedderError.value = '';
  // Env config changes are kept only after a successful save; canceling / closing on a non-env tab always discards them → reloaded on next open
  resetEnvState();
  resetSherryState();
};

// The tab's lifetime drives the load and the reset (the dialog's @show/@hide).
onMounted(loadContent);
onBeforeUnmount(onHide);
</script>

<style scoped>
/* The tab strip keeps its height and the tab body scrolls inside it, so the
   save / cancel row below stays pinned at the bottom-right of the panel instead
   of scrolling away with a long form. */
:deep(.p-tabview) {
  display: flex;
  flex-direction: column;
  flex: 1 1 auto;
  min-height: 0;
}

/* This PrimeVue version renders the strip as .p-tabview-tablist-container
   (there is no .p-tabview-nav): keep it at its own height so the panels area
   below is the only thing that scrolls. */
:deep(.p-tabview-tablist-container) {
  flex-shrink: 0;
}

/* Narrow right column: the seven tab headers must stay readable instead of
   being squeezed. PrimeVue already scrolls the strip's scroll-container
   horizontally, but its items shrink — pin their natural width, keep them on
   one line, and re-enable a thin scrollbar (PrimeVue hides it by default) so
   the remaining tabs are discoverable. */
:deep(.p-tabview-tablist-scroll-container) {
  overflow-x: auto;
  scrollbar-width: thin;
}

:deep(.p-tabview-tablist-scroll-container::-webkit-scrollbar) {
  display: block;
  height: 6px;
}

:deep(.p-tabview-tablist) {
  flex-shrink: 0;
  flex-wrap: nowrap;
}

:deep(.p-tabview-tablist-item) {
  flex-shrink: 0;
  white-space: nowrap;
}

:deep(.p-tabview-panels) {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
}

/* At desktop widths use a persistent category list beside the form. */
@container (min-width: 850px) {
  :deep(.p-tabview) {
    flex-direction: row;
    gap: 20px;
  }
  :deep(.p-tabview-tablist-container) {
    max-width: 200px;
    overflow: auto;
    padding-right: 8px;
    border-right: 1px solid var(--line);
  }
  :deep(.p-tabview-tablist) {
    flex-direction: column;
    align-items: stretch;
    border: 0;
  }
  :deep(.p-tabview-tablist-item) {
    text-align: left;
  }
  :deep(.p-tabview-tablist-item-link) {
    justify-content: flex-start;
  }
  :deep(.p-tabview-active-bar) {
    display: none;
  }
  :deep(.p-tabview-panels) {
    min-width: 0;
    padding-top: 0;
  }
}
</style>
