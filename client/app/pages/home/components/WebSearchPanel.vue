<template>
  <!-- Right-sidebar tab body: the single editing surface for web search
       (backend choice per session + both providers' configuration). The keys it
       owns — TAVILY_API_KEY and the SEARXNG_* group — live in the gitignored
       .network file and are WITHHELD from the Model Config tab, so this panel reads
       them from the search state payload and writes them through
       PUT /network-config. Mounted/unmounted with its tab. -->
  <div class="flex flex-col gap-3 h-full min-h-0 p-4 min-w-[280px]">
    <div class="flex-1 min-h-0 overflow-y-auto flex flex-col gap-4">
      <!-- ── Section 1: backend choice (per session) ─────────────────────── -->
      <section class="flex flex-col gap-2">
        <div class="flex items-baseline justify-between gap-2">
          <span class="text-sm font-semibold text-gray-700 dark:text-gray-200">
            {{ t('webSearch.backend.title') }}
          </span>
          <button
            v-if="state && state.backend"
            type="button"
            class="text-xs text-theme-main hover:underline"
            data-test="web-search-follow-default"
            :disabled="backendBusy"
            v-debounce:click.300="() => choose(null)">
            {{ t('webSearch.backend.followDefault') }}
          </button>
        </div>
        <span class="text-xs text-gray-400 dark:text-gray-500">{{ t('webSearch.backend.hint') }}</span>
        <span
          v-if="!sessionId"
          class="text-xs text-amber-600 dark:text-amber-400"
          data-test="web-search-no-session">
          {{ t('webSearch.backend.noSession') }}
        </span>

        <template v-if="noBackendConfigured">
          <div
            class="rounded-lg border border-solid border-amber-300/70 bg-amber-50/60 px-3 py-2 text-xs text-amber-700 dark:border-amber-500/40 dark:bg-amber-500/10 dark:text-amber-300"
            data-test="web-search-none-configured">
            {{ t('webSearch.backend.none') }}
          </div>
        </template>
        <template v-else>
          <button
            v-for="option in BACKEND_OPTIONS"
            :key="option.id"
            type="button"
            class="flex w-full items-start gap-2 rounded-lg border border-solid px-3 py-2 text-left transition-colors"
            :class="
              selectedBackend === option.id
                ? 'border-theme-main bg-theme-main/5'
                : 'border-gray-light dark:border-[#555]'
            "
            :disabled="!sessionId || !available(option.id) || backendBusy"
            :aria-busy="backendBusy && selectedBackend === option.id"
            :data-test="`web-search-backend-${option.id}`"
            v-debounce:click.300="() => choose(option.id)">
            <i
              v-if="backendBusy && selectedBackend === option.id"
              class="pi pi-spin pi-spinner mt-1 text-xs text-theme-main"
              aria-hidden="true"></i>
            <i
              v-else
              class="pi mt-1 text-xs"
              :class="[
                selectedBackend === option.id ? 'pi-circle-fill' : 'pi-circle',
                available(option.id) ? 'text-theme-main' : 'text-gray-300 dark:text-gray-600'
              ]"></i>
            <span class="min-w-0 flex-1">
              <span class="block text-sm text-theme-main">
                {{ t(`webSearch.backends.${option.id}.name`) }}
              </span>
              <span class="block text-xs text-gray-400 dark:text-gray-500">
                {{ t(`webSearch.backends.${option.id}.desc`) }}
              </span>
              <!-- Unconfigured rows stay visible but inert: the reason (and the
                   fix) is the point of showing them at all. -->
              <span
                v-if="!available(option.id)"
                class="mt-1 block text-[11px] text-amber-600 dark:text-amber-400">
                {{ t(`webSearch.backends.${option.id}.unconfigured`) }}
              </span>
            </span>
          </button>
        </template>

        <div
          v-if="state && !noBackendConfigured"
          class="flex flex-wrap items-center gap-2 text-xs">
          <span class="text-gray-500 dark:text-gray-400">
            {{ t('webSearch.backend.effective', { name: backendLabel(state.effective) }) }}
          </span>
          <span
            v-if="degraded"
            class="rounded-full bg-amber-100 px-2 py-0.5 text-amber-700 dark:bg-amber-500/20 dark:text-amber-300"
            data-test="web-search-degraded">
            {{ t('webSearch.backend.degraded') }}
          </span>
          <span
            v-if="state.pending"
            class="rounded-full bg-gray-100 px-2 py-0.5 text-gray-500 dark:bg-gray-800 dark:text-gray-400"
            data-test="web-search-pending">
            {{ t('webSearch.backend.pending') }}
          </span>
        </div>
      </section>

      <!-- ── Section 2: SearXNG connection (global, .env) ────────────────── -->
      <section class="flex flex-col gap-2">
        <div class="flex items-baseline justify-between gap-2">
          <span class="text-sm font-semibold text-gray-700 dark:text-gray-200">
            {{ t('webSearch.searxng.title') }}
          </span>
          <button
            type="button"
            class="text-xs text-theme-main hover:underline"
            :aria-expanded="searxngOpen"
            data-test="web-search-searxng-toggle"
            @click="searxngOpen = !searxngOpen">
            {{ searxngOpen ? t('webSearch.searxng.collapse') : t('webSearch.searxng.expand') }}
          </button>
        </div>
        <div
          v-if="searxngOpen"
          class="flex flex-col gap-2 rounded-lg border border-solid border-gray-light px-3 py-2 dark:border-[#555]"
          data-test="web-search-searxng-form">
          <label class="flex flex-col gap-1">
            <span class="text-xs text-gray-500 dark:text-gray-400">{{ t('webSearch.searxng.url') }}</span>
            <InputText
              v-model="form.url"
              placeholder="http://localhost:8888"
              data-test="web-search-searxng-url" />
          </label>
          <label class="flex flex-col gap-1">
            <span class="text-xs text-gray-500 dark:text-gray-400">{{ t('webSearch.searxng.proxy') }}</span>
            <InputText
              v-model="form.proxy"
              placeholder="http://127.0.0.1:7890"
              data-test="web-search-searxng-proxy" />
          </label>
          <label class="flex flex-col gap-1">
            <span class="text-xs text-gray-500 dark:text-gray-400">{{ t('webSearch.searxng.engines') }}</span>
            <InputText
              v-model="form.engines"
              placeholder="google,bing,duckduckgo"
              data-test="web-search-searxng-engines" />
            <span class="text-[11px] text-gray-400 dark:text-gray-500">{{ t('webSearch.searxng.enginesHint') }}</span>
          </label>
          <label class="flex flex-col gap-1">
            <span class="text-xs text-gray-500 dark:text-gray-400">{{ t('webSearch.searxng.categories') }}</span>
            <Select
              v-model="form.categories"
              :options="CATEGORY_OPTIONS"
              option-label="label"
              option-value="value"
              data-test="web-search-searxng-categories" />
          </label>
          <label class="flex items-center justify-between gap-2">
            <span class="min-w-0">
              <span class="block text-xs text-gray-500 dark:text-gray-400">{{ t('webSearch.searxng.verifyTls') }}</span>
              <span class="block text-[11px] text-gray-400 dark:text-gray-500">
                {{ t('webSearch.searxng.verifyTlsHint') }}
              </span>
            </span>
            <ToggleSwitch
              v-model="form.verifyTls"
              data-test="web-search-searxng-verify-tls" />
          </label>

          <!-- Runtime view (what THIS process loaded at boot) vs the file: a diff
               means the saved value still needs a backend restart to apply. -->
          <div
            v-if="runtimeDiffers"
            class="text-[11px] text-amber-600 dark:text-amber-400"
            data-test="web-search-restart-hint">
            {{ t('webSearch.searxng.restartHint') }}
          </div>

          <div class="flex items-center justify-end gap-2">
            <span
              v-if="saveState === 'saved'"
              class="text-xs text-green-600 dark:text-green-400"
              data-test="web-search-saved">
              {{ t('webSearch.searxng.saved') }}
            </span>
            <span
              v-else-if="saveState === 'failed'"
              class="text-xs text-red-500 dark:text-red-400"
              data-test="web-search-save-failed">
              {{ t('webSearch.searxng.saveFailed') }}
            </span>
            <Button
              :label="t('webSearch.searxng.save')"
              icon="pi pi-save"
              size="small"
              :loading="saving"
              :disabled="saving"
              data-test="web-search-searxng-save"
              v-debounce:click.500="saveSearxng" />
          </div>
        </div>
        <div
          v-else
          class="truncate text-xs text-gray-400 dark:text-gray-500"
          data-test="web-search-searxng-summary">
          {{ searxngSummary }}
        </div>
      </section>

      <!-- ── Section 3: Tavily (global, .env; the key is write-only) ─────── -->
      <section class="flex flex-col gap-2">
        <span class="text-sm font-semibold text-gray-700 dark:text-gray-200">
          {{ t('webSearch.tavily.title') }}
        </span>
        <div
          class="flex flex-col gap-2 rounded-lg border border-solid border-gray-light px-3 py-2 dark:border-[#555]"
          data-test="web-search-tavily-status">
          <div class="flex items-center gap-2 text-xs">
            <i
              class="pi text-xs"
              :class="tavilyStatusIcon"></i>
            <span class="text-gray-600 dark:text-gray-300">{{ tavilyStatusText }}</span>
          </div>
          <label class="flex flex-col gap-1">
            <span class="text-xs text-gray-500 dark:text-gray-400">{{ t('webSearch.tavily.keyLabel') }}</span>
            <InputText
              v-model="tavilyDraft"
              type="password"
              autocomplete="off"
              :placeholder="t('webSearch.tavily.keyPlaceholder')"
              data-test="web-search-tavily-key" />
          </label>
          <div class="flex items-center justify-end gap-2">
            <span
              v-if="tavilyState === 'saved'"
              class="text-xs text-green-600 dark:text-green-400"
              data-test="web-search-tavily-saved">
              {{ t('webSearch.tavily.saved') }}
            </span>
            <span
              v-else-if="tavilyState === 'failed'"
              class="text-xs text-red-500 dark:text-red-400"
              data-test="web-search-tavily-save-failed">
              {{ t('webSearch.tavily.saveFailed') }}
            </span>
            <Button
              :label="t('webSearch.tavily.clear')"
              icon="pi pi-trash"
              size="small"
              severity="secondary"
              :loading="tavilyBusy"
              :disabled="tavilyBusy"
              data-test="web-search-tavily-clear"
              v-debounce:click.500="clearTavilyKey" />
            <Button
              :label="t('webSearch.tavily.save')"
              icon="pi pi-save"
              size="small"
              :loading="tavilyBusy"
              :disabled="tavilyBusy || !tavilyDraft.trim()"
              data-test="web-search-tavily-save"
              v-debounce:click.500="saveTavilyKey" />
          </div>
          <span class="text-[11px] text-gray-400 dark:text-gray-500">{{ t('webSearch.tavily.hint') }}</span>
        </div>
      </section>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import messages from '@/i18n/locales/components/WebSearchPanel.json';
import { useRoute } from 'vue-router';
import type { SearchBackend, SearchBackendState } from '~/composables/bridge/session';

const { t } = useI18n({ useScope: 'local', messages });

/** Which session's backend the panel reads and writes (the open one). */
const route = useRoute();
const sessionId = computed(() => (typeof route.params.sid === 'string' ? route.params.sid : ''));

/** Web-search store: the per-session state and the choice writer. */
const store = useWebSearchStore();

/** The two selectable backends, in display order. */
const BACKEND_OPTIONS: ReadonlyArray<{ id: SearchBackend }> = [{ id: 'tavily' }, { id: 'searxng' }];

/** Search categories SearXNG accepts (empty = its own default). */
const CATEGORY_OPTIONS: Array<{ label: string; value: string }> = [
  { label: '', value: '' },
  { label: 'general', value: 'general' },
  { label: 'it', value: 'it' },
  { label: 'science', value: 'science' },
  { label: 'files', value: 'files' },
  { label: 'images', value: 'images' },
  { label: 'news', value: 'news' }
];

/** `.env` keys the SearXNG form owns. */
const SEARXNG_KEYS = {
  url: 'SEARXNG_URL',
  proxy: 'SEARXNG_PROXY',
  engines: 'SEARXNG_ENGINES',
  categories: 'SEARXNG_CATEGORIES',
  verifyTls: 'SEARXNG_VERIFY_TLS'
} as const;

const saving = ref(false);
/** A backend-choice write is in flight (the rows' radio turns into a spinner). */
const backendBusy = ref(false);
const saveState = ref<'idle' | 'saved' | 'failed'>('idle');
/** The SearXNG card starts expanded so first-time users see the actual fields. */
const searxngOpen = ref(true);
/** The .env file view has been copied into the form (once per session). */
const formAdopted = ref(false);

/** The editable .env form (file values, i.e. what a save would write). */
const form = ref({ url: '', proxy: '', engines: '', categories: '', verifyTls: true });
/** The same keys as loaded, to send only real changes. */
const original = ref({ ...form.value });

/** Tavily's draft key (never pre-filled: the server never sends the value back). */
const tavilyDraft = ref('');
const tavilyBusy = ref(false);
const tavilyState = ref<'idle' | 'saved' | 'failed'>('idle');

/** The session's backend state (null until the first read lands). */
const state = computed(() => store.stateFor(sessionId.value));

/** The radio selection: the session's explicit choice, falling back to effective. */
const selectedBackend = computed<SearchBackend | null>(() =>
  state.value ? (state.value.backend ?? state.value.effective) : null
);

/** Neither provider is available — the tool answers "unavailable" today. */
const noBackendConfigured = computed(
  () => !!state.value && !state.value.tavily_available && !state.value.searxng.configured
);

/** Chosen Tavily, but the tool serves from SearXNG (Tavily key rejected/expired). */
const degraded = computed(
  () => !!state.value && state.value.backend === 'tavily' && state.value.effective === 'searxng'
);

/**
 * Whether one backend option can be picked (its provider is configured).
 * @param backend
 */
const available = (backend: SearchBackend): boolean =>
  backend === 'tavily' ? state.value?.tavily_available === true : state.value?.searxng.configured === true;

/**
 * Display name of a backend id.
 * @param backend
 */
const backendLabel = (backend: SearchBackend): string => t(`webSearch.backends.${backend}.name`);

/** Tavily's three configuration states (file vs the running process). */
const tavilyStatusText = computed(() => {
  const inFile = state.value?.env?.tavily_key_present === true;
  const active = state.value?.tavily_available === true;
  if (!inFile) return t('webSearch.tavily.notConfigured');
  return active ? t('webSearch.tavily.configured') : t('webSearch.tavily.configuredPending');
});

/** Icon matching the state above (green only once it is live in this process). */
const tavilyStatusIcon = computed(() => {
  const inFile = state.value?.env?.tavily_key_present === true;
  const active = state.value?.tavily_available === true;
  if (!inFile) return 'pi-times-circle text-gray-400 dark:text-gray-500';
  return active ? 'pi-check-circle text-green-500' : 'pi-clock text-amber-500';
});

/**
 * Whether the saved file values differ from what THIS process loaded at boot —
 * i.e. whether a restart is still owed. Compare the two fields the state
 * payload reports (url / proxy presence); the rest apply on the next boot too,
 * but the URL is the one a user changes most.
 * @returns True when a restart is needed for the draft to take effect.
 */
const runtimeDiffers = computed(() => {
  if (!state.value || !formAdopted.value) return false;
  const runtime = state.value.searxng;
  return (
    form.value.url.trim() !== runtime.url.trim() ||
    form.value.proxy.trim() !== (runtime.proxy ?? '').trim() ||
    form.value.engines.trim() !== (runtime.engines ?? '').trim() ||
    form.value.categories.trim() !== (runtime.categories ?? '').trim() ||
    form.value.verifyTls !== runtime.verify_tls
  );
});

/** Collapsed-state summary: the configured URL, or an explicit not-configured hint. */
const searxngSummary = computed(() => form.value.url.trim() || t('webSearch.searxng.notConfigured'));

/**
 * Copy the FILE view of the search keys into the editable form. Runs once per
 * session (a later re-read — a save's refresh included — must not clobber a
 * half-edited draft).
 * @param view The state payload's `env` block.
 */
function adoptEnvView(view: SearchBackendState['env']): void {
  form.value = {
    url: view.searxng_url ?? '',
    proxy: view.searxng_proxy ?? '',
    engines: view.searxng_engines ?? '',
    categories: view.searxng_categories ?? '',
    verifyTls: view.searxng_verify_tls !== false
  };
  original.value = { ...form.value };
  formAdopted.value = true;
}

/**
 * Choose a backend for the open session (`null` follows the environment
 * default). A mid-turn choice is parked by the backend — the panel shows it.
 * @param backend
 */
async function choose(backend: SearchBackend | null): Promise<void> {
  const sid = sessionId.value;
  if (!sid || backendBusy.value) return;
  backendBusy.value = true;
  try {
    await store.select(sid, backend);
  } finally {
    backendBusy.value = false;
  }
}

/**
 * Persist the drafted Tavily key. The value is WRITE-ONLY: the server never
 * sends a stored key back, so the field starts empty on every mount.
 */
async function saveTavilyKey(): Promise<void> {
  const value = tavilyDraft.value.trim();
  if (!value) return;
  tavilyBusy.value = true;
  tavilyState.value = 'idle';
  const written = await writeNetworkConfig({ TAVILY_API_KEY: value });
  tavilyBusy.value = false;
  if (written) {
    tavilyDraft.value = '';
    tavilyState.value = 'saved';
    await store.hydrate(sessionId.value);
  } else {
    tavilyState.value = 'failed';
  }
}

/** Remove the Tavily key from `.network` (the tool falls back to SearXNG / the stub). */
async function clearTavilyKey(): Promise<void> {
  tavilyBusy.value = true;
  tavilyState.value = 'idle';
  const written = await writeNetworkConfig({ TAVILY_API_KEY: '' });
  tavilyBusy.value = false;
  if (written) {
    tavilyDraft.value = '';
    tavilyState.value = 'saved';
    await store.hydrate(sessionId.value);
  } else {
    tavilyState.value = 'failed';
  }
}

/** Write the SearXNG form back to `.network` (only the keys that changed). */
async function saveSearxng(): Promise<void> {
  saving.value = true;
  saveState.value = 'idle';
  const changes: Record<string, string> = {};
  if (form.value.url.trim() !== original.value.url.trim()) changes[SEARXNG_KEYS.url] = form.value.url.trim();
  if (form.value.proxy.trim() !== original.value.proxy.trim()) changes[SEARXNG_KEYS.proxy] = form.value.proxy.trim();
  if (form.value.engines.trim() !== original.value.engines.trim())
    changes[SEARXNG_KEYS.engines] = form.value.engines.trim();
  if (form.value.categories.trim() !== original.value.categories.trim())
    changes[SEARXNG_KEYS.categories] = form.value.categories.trim();
  if (form.value.verifyTls !== original.value.verifyTls)
    changes[SEARXNG_KEYS.verifyTls] = form.value.verifyTls ? 'true' : 'false';

  if (Object.keys(changes).length === 0) {
    saving.value = false;
    saveState.value = 'saved';
    return;
  }
  const written = await writeNetworkConfig(changes);
  saving.value = false;
  if (written) {
    original.value = { ...form.value };
    saveState.value = 'saved';
    // The runtime value only changes at the next boot; the state payload still
    // reports the old one, which is exactly what `runtimeDiffers` surfaces.
    await store.hydrate(sessionId.value);
  } else {
    saveState.value = 'failed';
  }
}

// The panel is mounted with its tab; the mount drives the state read, which is
// ALSO the form's source — the search keys are withheld from GET /env, so the
// state payload carries the file view this panel edits.
onMounted(() => {
  if (sessionId.value) void store.hydrate(sessionId.value);
});

// Session switches reuse the tab (it lives in the shell, not the page): re-read
// for the session now on screen, let the new file view refill the form, and
// reveal the fields again instead of carrying over a previous collapse.
watch(sessionId, sid => {
  formAdopted.value = false;
  searxngOpen.value = true;
  if (sid) void store.hydrate(sid);
});

// The state lands asynchronously (and again after every save): adopt the FILE
// view the first time, so a save's re-read cannot wipe the draft.
watch(
  () => state.value?.env,
  view => {
    if (view && !formAdopted.value) adoptEnvView(view);
  },
  { immediate: true }
);
</script>
