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
                <p class="m-0 text-xs text-gray-400 dark:text-gray-500">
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
                class="m-0 rounded-lg border border-solid border-sky-100 bg-sky-50/60 px-3 py-2 text-xs leading-relaxed text-sky-800 dark:border-sky-900/50 dark:bg-sky-950/30 dark:text-sky-300"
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
import AvatarCropDialog from './AvatarCropDialog.vue';
import { useConfigBackground } from './use-config-background';
import { useConfigCodeEmbedder } from './use-config-code-embedder';
import { useConfigEnv } from './use-config-env';
import { useConfigSherry } from './use-config-sherry';
import LlmModelManager from './LlmModelManager.vue';
import CudaPackCard from './CudaPackCard.vue';
import ModelCapsSection from './ModelCapsSection.vue';
import ReplayAllowlistEditor from './ReplayAllowlistEditor.vue';
import I18nPanel from './I18nPanel.vue';
import ShortcutSettingsSection from './ShortcutSettingsSection.vue';
import DesktopSettingsSection from './DesktopSettingsSection.vue';
import SafetyFilterPanel from './SafetyFilterPanel.vue';
import LspConfigSection from './LspConfigSection.vue';
import { useRightSidebarStore } from '~/stores/right-sidebar';
import { logUtil } from '~/utils/log';

/** The web-search settings live in their own right-sidebar tab; jump straight there from Model Config. */
const rightSidebar = useRightSidebarStore();
const openWebSearchPanel = (): void => {
  rightSidebar.openTab('webSearch');
};

const { t } = useI18n({ useScope: 'local', messages });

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

const {
  sherryEntries,
  originalSherryValues,
  sherryLoadError,
  sherryHasChanges,
  sherryEntryLabel,
  sherryEntryHint,
  sherryAtDefaults,
  resetSherryDefaults,
  loadSherryConfig,
  persistSherryChanges,
  resetSherryState
} = useConfigSherry(t);

const {
  codeEmbedder,
  codeEmbedderBusy,
  codeEmbedderError,
  formatCodeEmbedderSize,
  refreshCodeEmbedderStatus,
  onCodeEmbedderAction
} = useConfigCodeEmbedder(t, activeTabValue);

const {
  backgroundUrl,
  originalBackgroundUrl,
  backgroundOpacityValue,
  backgroundOpacity,
  setBackground,
  backgroundPreviewOverlayStyle,
  backgroundAspect,
  cropVisible,
  cropSource,
  cropAspectRatio,
  cropOutput,
  cropTitle,
  onBackgroundSelect,
  fileLabelText,
  onCropConfirmed,
  loadContent
} = useConfigBackground(t, loading);

const {
  originalEnvValues,
  envLoadError,
  roleEffective,
  envHasChanges,
  groupTitle,
  downloadGroupFor,
  modelTabGroups,
  appConfigGroups,
  groupHasChanges,
  groupValues,
  configuredSecrets,
  applyModelProfile,
  loadEnvConfig,
  persistEnvChanges,
  resetEnvState
} = useConfigEnv(t);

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
