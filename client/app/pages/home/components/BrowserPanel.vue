<template>
  <div
    class="flex h-full min-h-0 flex-col"
    data-test="browser-panel">
    <!-- Address bar: back / forward / reload, the URL, and the Go button. The panel is a
         window the user can resize (the sidebar's drag handle) or maximize (the
         strip's button), so no extra chrome is invented here. -->
    <div
      class="flex shrink-0 items-center gap-1 border-b border-solid border-gray-100 px-2 py-1.5 dark:border-gray-800">
      <Button
        icon="pi pi-arrow-left"
        size="small"
        text
        severity="secondary"
        :disabled="!canBack"
        :title="t('browser.back')"
        :aria-label="t('browser.back')"
        data-test="browser-back"
        @click="navStep(-1)" />
      <Button
        icon="pi pi-arrow-right"
        size="small"
        text
        severity="secondary"
        :disabled="!canForward"
        :title="t('browser.forward')"
        :aria-label="t('browser.forward')"
        data-test="browser-forward"
        @click="navStep(1)" />
      <Button
        icon="pi pi-refresh"
        size="small"
        text
        severity="secondary"
        :disabled="!pageUrl || devtoolsOn"
        :title="t('browser.reload')"
        :aria-label="t('browser.reload')"
        data-test="browser-reload"
        @click="reload" />
      <!-- Free size (ZCode's responsive mode): the page renders in a fixed
           emulated frame the user resizes with the handles around it. -->
      <Button
        :icon="responsive ? 'pi pi-expand' : 'pi pi-tablet'"
        size="small"
        text
        :severity="responsive ? 'primary' : 'secondary'"
        :aria-pressed="responsive"
        :title="responsive ? t('browser.freeSizeOff') : t('browser.freeSizeOn')"
        :aria-label="responsive ? t('browser.freeSizeOff') : t('browser.freeSizeOn')"
        data-test="browser-free-size"
        @click="toggleResponsive" />
      <!-- DevTools: in CDP mode this opens the real inspector target and the
           panel watches it (the backend builds the devtools:// frontend URL, so
           the debug port never leaves the process); in iframe mode a cross-origin
           frame cannot hand out devtools, so the honest substitute is opening the
           page in a real window (ZCode calls <webview>.openDevTools()). -->
      <Button
        :icon="devtoolsOn ? 'pi pi-arrow-left' : 'pi pi-external-link'"
        size="small"
        text
        :severity="devtoolsOn ? 'primary' : 'secondary'"
        :disabled="!pageUrl"
        :title="devtoolsOn ? t('browser.devtoolsReturn') : t('browser.devtoolsHint')"
        :aria-label="devtoolsOn ? t('browser.devtoolsReturn') : t('browser.devtools')"
        data-test="browser-devtools"
        @click="devtoolsAction" />
      <div class="relative min-w-0 flex-1">
        <InputText
          v-model="address"
          :placeholder="t('browser.placeholder')"
          class="w-full font-mono text-xs"
          autocomplete="off"
          spellcheck="false"
          data-test="browser-address"
          @keyup.enter="go"
          @focus="historyOpen = true"
          @input="historyOpen = true"
          @blur="closeHistorySoon" />
        <BrowserHistoryDropdown
          :query="address"
          :open="historyOpen"
          :session-id="sessionId"
          @select="onHistorySelect" />
      </div>
      <Button
        icon="pi pi-sign-in"
        size="small"
        outlined
        :title="t('browser.go')"
        :aria-label="t('browser.go')"
        data-test="browser-go"
        :loading="navigating"
        v-debounce:click.300="go" />
    </div>

    <!-- The page. An iframe is what a web client can offer (the desktop build's
         webview is a separate runtime); sites that refuse framing (X-Frame-Options
         / CSP frame-ancestors) stay blank, which the empty state below names. -->
    <!-- Free-size controls: the frame's width / height and its scale, right under
         the address row and only while free size is on (ZCode's
         BrowserViewportToolbar shows its sizing controls the same way). -->
    <div
      v-if="responsive"
      class="flex shrink-0 flex-wrap items-center justify-center gap-2 border-b border-solid border-gray-100 px-2 py-1.5 text-[11px] text-gray-500 dark:border-gray-800 dark:text-gray-400"
      data-test="browser-size-row">
      <label class="flex items-center gap-1">
        <span>{{ t('browser.width') }}</span>
        <input
          v-model.number="draftWidth"
          type="number"
          :min="BROWSER_VIEWPORT_LIMITS.minWidth"
          :max="BROWSER_VIEWPORT_LIMITS.maxWidth"
          class="w-16 rounded border border-solid border-gray-200 bg-transparent px-1 py-0.5 font-mono text-[11px] text-theme-main outline-none dark:border-gray-700"
          data-test="browser-width-input"
          @change="applySize" />
      </label>
      <label class="flex items-center gap-1">
        <span>{{ t('browser.height') }}</span>
        <input
          v-model.number="draftHeight"
          type="number"
          :min="BROWSER_VIEWPORT_LIMITS.minHeight"
          :max="BROWSER_VIEWPORT_LIMITS.maxHeight"
          class="w-16 rounded border border-solid border-gray-200 bg-transparent px-1 py-0.5 font-mono text-[11px] text-theme-main outline-none dark:border-gray-700"
          data-test="browser-height-input"
          @change="applySize" />
      </label>
      <label class="flex items-center gap-1">
        <span>{{ t('browser.zoom') }}</span>
        <select
          :value="zoom"
          class="rounded border border-solid border-gray-200 bg-transparent px-1 py-0.5 text-[11px] text-theme-main outline-none dark:border-gray-700 dark:bg-gray-900"
          :aria-label="t('browser.zoom')"
          data-test="browser-zoom-input"
          @change="onZoomChange">
          <option
            v-for="option in BROWSER_ZOOM_OPTIONS"
            :key="option"
            :value="option">
            {{ option === 'fit' ? t('browser.zoomFit', { percent: Math.round(frameScale * 100) }) : `${option}%` }}
          </option>
        </select>
      </label>
    </div>

    <!-- CDP mode keeps one thin status line: a dropped backend reconnects on its
         own, and a refused command shows here instead of a toast storm. -->
    <div
      v-if="cdp && statusHint"
      class="flex shrink-0 items-center gap-1 border-b border-solid border-gray-100 px-2 py-1 text-[11px] text-amber-600 dark:border-gray-800 dark:text-amber-400"
      data-test="browser-status">
      <i
        class="pi text-[10px]"
        :class="connected ? 'pi-exclamation-circle' : 'pi-spin pi-spinner'" />
      <span class="min-w-0 truncate">{{ statusHint }}</span>
    </div>

    <div
      ref="canvasRef"
      class="min-h-0 flex-1 bg-white dark:bg-gray-900"
      :class="responsive ? 'overflow-auto bg-gray-100 p-4 dark:bg-gray-950' : ''">
      <!-- Free-size canvas: the frame is laid out at the emulated size and scaled
           down to fit the panel (ZCode's `fit` zoom), centred like a device. -->
      <div
        v-if="responsive && pageUrl"
        class="flex min-h-full w-max min-w-full items-center justify-center"
        data-test="browser-free-canvas">
        <div
          class="relative bg-white shadow-sm ring-1 ring-gray-200 dark:ring-gray-700"
          :style="{ width: `${viewport.width * frameScale}px`, height: `${viewport.height * frameScale}px` }"
          data-test="browser-free-frame">
          <div
            class="origin-top-left bg-white"
            :style="{
              width: `${viewport.width}px`,
              height: `${viewport.height}px`,
              transform: `scale(${frameScale})`
            }"
            :data-responsive-width="viewport.width"
            :data-responsive-height="viewport.height">
            <div
              v-if="cdp && frameSrc"
              class="h-full w-full outline-none"
              tabindex="0"
              data-test="browser-free-cdp-surface"
              @keydown="onKeyDown"
              @keyup="onKeyUp">
              <img
                :src="frameSrc"
                class="h-full w-full border-0 outline-none"
                alt=""
                draggable="false"
                data-test="browser-frame"
                @pointerdown="onPointer($event, 'down')"
                @pointerup="onPointer($event, 'up')"
                @pointermove="onPointer($event, 'move')"
                @wheel.prevent="onWheel" />
            </div>
            <div
              v-else-if="cdp"
              class="flex h-full w-full items-center justify-center text-xs text-gray-400 dark:text-gray-500">
              {{ t('browser.connecting') }}
            </div>
            <iframe
              v-else
              :key="`${frameKey}-${responsive}`"
              :src="pageUrl"
              class="h-full w-full border-0"
              referrerpolicy="no-referrer"
              sandbox="allow-forms allow-modals allow-popups allow-same-origin allow-scripts"
              data-test="browser-frame" />
          </div>
          <!-- Eight handles, ZCode's own set: four edges (a grip appears on
               hover) and four corners; pointer capture + keyboard arrows. -->
          <div
            v-for="handle in RESIZE_HANDLES"
            :key="handle.key"
            class="group/handle absolute z-30 touch-none outline-none"
            :class="handle.className"
            :style="handle.style"
            role="separator"
            :tabindex="0"
            :aria-label="t('browser.resizeHandle')"
            :data-test="`browser-resize-${handle.key}`"
            @pointerdown="beginResize(handle, $event)"
            @pointermove="onResizeMove($event)"
            @pointerup="endResize($event)"
            @pointercancel="endResize($event)"
            @lostpointercapture="endResize($event)"
            @keydown="onResizeKey(handle, $event)">
            <i
              v-if="handle.grip"
              class="pointer-events-none absolute left-1/2 top-1/2 -translate-x-1/2 -translate-y-1/2 text-[10px] text-gray-300 opacity-0 transition-opacity group-hover/handle:opacity-100 dark:text-gray-600"
              :class="handle.grip" />
          </div>
        </div>
      </div>
      <div
        v-else-if="cdp"
        class="h-full w-full outline-none"
        tabindex="0"
        data-test="browser-cdp-surface"
        @keydown="onKeyDown"
        @keyup="onKeyUp">
        <img
          v-if="frameSrc"
          :src="frameSrc"
          class="h-full w-full border-0 object-contain outline-none"
          alt=""
          draggable="false"
          data-test="browser-frame"
          @pointerdown="onPointer($event, 'down')"
          @pointerup="onPointer($event, 'up')"
          @pointermove="onPointer($event, 'move')"
          @wheel.prevent="onWheel" />
        <div
          v-else
          class="flex h-full items-center justify-center text-xs text-gray-400 dark:text-gray-500">
          {{ t('browser.connecting') }}
        </div>
      </div>
      <iframe
        v-else-if="pageUrl"
        :key="frameKey"
        :src="pageUrl"
        class="h-full w-full border-0"
        referrerpolicy="no-referrer"
        sandbox="allow-forms allow-modals allow-popups allow-same-origin allow-scripts"
        data-test="browser-frame" />
      <div
        v-else
        class="flex h-full flex-col items-center justify-center gap-2 px-4 text-center text-xs text-gray-400 dark:text-gray-500"
        data-test="browser-empty">
        <i class="pi pi-desktop text-lg"></i>
        <span>{{ t('browser.empty') }}</span>
        <span
          v-if="!cdp"
          class="text-[11px]"
          >{{ t('browser.framingHint') }}</span
        >
        <div class="mt-1 flex flex-wrap justify-center gap-1.5">
          <button
            v-for="link in QUICK_LINKS"
            :key="link.url"
            type="button"
            class="cursor-pointer rounded border border-solid border-gray-200 px-2 py-0.5 text-[11px] text-gray-500 hover:border-theme-main hover:text-theme-main dark:border-gray-700 dark:text-gray-400"
            @click="quickLink(link.url)">
            {{ link.label }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>

<script lang="ts" setup>
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import messages from '@/i18n/locales/components/BrowserPanel.json';
import BrowserHistoryDropdown from './BrowserHistoryDropdown.vue';
import { useRoute } from 'vue-router';
// Stable module specifiers so tests can vi.mock the channel / the bridge (the
// unimport injection is compile-time and leaves bare symbols unmockable).
/* eslint-disable @typescript-eslint/no-restricted-imports */
import { BrowserChannel } from '~/composables/browser-channel';
import { fetchBrowserStatus } from '~/composables/bridge/toolbox';
/* eslint-enable @typescript-eslint/no-restricted-imports */
// Stores are never auto-imported (unimport only walks app/composables).
import { BROWSER_VIEWPORT_LIMITS, BROWSER_ZOOM_OPTIONS, normalizeUrl, useToolboxStore } from '~/stores/toolbox';
import { useBrowserCdpInput } from './use-browser-cdp-input';
import { RESIZE_HANDLES, useBrowserViewport } from './use-browser-viewport';

const { t } = useI18n({ useScope: 'local', messages });

const props = defineProps<{ payload?: { instance?: string; url?: string } }>();

const route = useRoute();
const store = useToolboxStore();

const sessionId = computed(() => (typeof route.params.sid === 'string' ? route.params.sid : ''));
/** The instance key the toolbox gave this tab (one per click). */
const instanceKey = computed(() => props.payload?.instance ?? 'browser');
/** THIS panel's identity: the session plus that key — several browsers /
 *  terminals coexist, each with its own history / scrollback. */
const stateKey = computed(() => `${sessionId.value}::${instanceKey.value}`);

/** Free-size mode and the emulated frame's size (per instance, in the store). */
const responsive = computed(() => store.browserFor(stateKey.value).responsive);
const viewport = computed(() => store.browserFor(stateKey.value).viewport);

/**
 * CDP mode: the backend hosts a real Chromium and streams it here.
 *
 * The mode is chosen once per mount from `GET /browser/status` — a default
 * install (feature off) keeps the iframe panel exactly as it was. In CDP mode
 * the panel watches JPEG frames and forwards pointer / wheel / keyboard events;
 * the backend performs every browser call, so no debug port ever reaches here.
 */
const cdp = computed(() => store.browserFor(stateKey.value).cdp);
const connected = computed(() => store.browserFor(stateKey.value).connected);
const frame = computed(() => store.browserFor(stateKey.value).frame);
const frameSrc = computed(() => (frame.value ? `data:image/jpeg;base64,${frame.value.data}` : ''));
const devtoolsOn = computed(() => store.browserFor(stateKey.value).devtools);
/**
 * The CSS-pixel width input events are expressed in.
 *
 * Free size emulates a device server-side, so the page's CSS pixels are the
 * STORE's viewport — a screencast frame can come back at a different pixel size
 * (Chrome's mobile emulation reports its own scale, measured 393x852 -> 554x1200),
 * and mapping with that size lands clicks off-target. Without the override the
 * frame's own size is the only truth.
 */
const inputWidth = computed(() =>
  responsive.value ? viewport.value.width : (frame.value?.width ?? viewport.value.width)
);
/** The channel instance for this panel (not reactive: it owns a socket). */
let channel: BrowserChannel | null = null;
const lastError = ref('');
/** True once the socket has been up — a drop afterwards is what deserves the hint. */
const everConnected = ref(false);
let errorTimer: ReturnType<typeof setTimeout> | null = null;

/** The status line's text: a transient error, or a drop we are retrying. */
const statusHint = computed(() => {
  if (lastError.value) return lastError.value;
  if (cdp.value && everConnected.value && !connected.value) return t('browser.reconnecting');
  return '';
});

const { onPointer, onWheel, onKeyDown, onKeyUp } = useBrowserCdpInput({
  cdp: () => cdp.value,
  inputWidth: () => inputWidth.value,
  getChannel: () => channel
});

const {
  canvasRef,
  frameScale,
  zoom,
  draftWidth,
  draftHeight,
  applySize,
  onZoomChange,
  toggleResponsive,
  beginResize,
  onResizeMove,
  endResize,
  onResizeKey,
  dispose: disposeViewport
} = useBrowserViewport({
  stateKey: () => stateKey.value,
  cdp,
  responsive,
  viewport,
  getChannel: () => channel
});

/**
 * Show one refused command in the status line, then fade it.
 * @param message
 */
function showError(message: string): void {
  endNavigate();
  lastError.value = message;
  if (errorTimer) clearTimeout(errorTimer);
  errorTimer = setTimeout(() => {
    lastError.value = '';
    errorTimer = null;
  }, 4000);
}

/**
 * Apply a `page` frame (navigation / history move / watch switch).
 * @param next
 * @param next.url
 * @param next.can_back
 * @param next.can_forward
 * @param next.kind
 * @param next.title
 */
function applyPage(next: {
  url: string;
  can_back: boolean;
  can_forward: boolean;
  kind?: string;
  title?: string;
}): void {
  everConnected.value = true;
  endNavigate();
  store.setBrowserNav(stateKey.value, {
    url: next.url,
    canBack: next.can_back,
    canForward: next.can_forward
  });
  // The frame names what is being watched, so the devtools toggle follows the
  // server's truth instead of guessing.
  store.setBrowserDevtools(stateKey.value, next.kind === 'devtools');
  if (next.url) lastError.value = '';
  // The devtools frontend is not a page the user browsed: only real pages enter
  // the history (its URL is a loopback devtools:// address).
  if (next.url && next.kind !== 'devtools') {
    void recordBrowserVisit(stateKey.value, next.url, next.title);
  }
}

/**
 * Walk the page's history (CDP) or the panel's own list (iframe).
 * @param direction
 */
function navStep(direction: -1 | 1): void {
  if (cdp.value) {
    channel?.send({ event: direction === -1 ? 'back' : 'forward' });
    return;
  }
  store.step(stateKey.value, direction);
}

/** The devtools button: the inspector (CDP) or a real window (iframe). */
function devtoolsAction(): void {
  if (!cdp.value) {
    openExternal();
    return;
  }
  const next = !devtoolsOn.value;
  store.setBrowserDevtools(stateKey.value, next); // optimistic; the page frame confirms
  channel?.send({ event: 'devtools', on: next });
}

onMounted(async () => {
  if (!sessionId.value) return;
  const status = await fetchBrowserStatus();
  store.setBrowserCdp(stateKey.value, status.enabled);
  if (!status.enabled) {
    // iframe mode: the tab payload's initial address is the first navigation.
    const initial = props.payload?.url;
    if (initial && !store.browserFor(stateKey.value).url) {
      address.value = initial;
      store.navigate(stateKey.value, initial);
    }
    return;
  }
  channel = new BrowserChannel(sessionId.value, {
    onReady: ready => {
      store.setBrowserCdp(stateKey.value, ready.enabled);
      store.setBrowserConnected(stateKey.value, true);
      applyPage(ready);
      // "Open in browser" from the file tree hands the panel its first address
      // through the tab payload; the server's page starts blank, so the panel
      // drives that first navigation itself.
      const initial = props.payload?.url;
      if (initial && !ready.url) channel?.send({ event: 'nav', url: initial });
    },
    onPage: applyPage,
    onFrame: next => store.setBrowserFrame(stateKey.value, next),
    onError: showError,
    onOpen: () => {
      everConnected.value = true;
      store.setBrowserConnected(stateKey.value, true);
    },
    onClose: () => {
      store.setBrowserConnected(stateKey.value, false);
      store.setBrowserFrame(stateKey.value, null);
    }
  });
  channel.connect();
});

onUnmounted(() => {
  disposeViewport();
  channel?.dispose();
  channel = null;
  store.setBrowserConnected(stateKey.value, false);
  if (errorTimer) clearTimeout(errorTimer);
  if (historyBlurTimer) clearTimeout(historyBlurTimer);
  if (navTimer) clearTimeout(navTimer);
});

/**
 * Open the page in a real browser window — the honest devtools story for an
 * iframe (a page cannot attach devtools to a frame; ZCode's button calls
 * Electron's `<webview>.openDevTools()` on its guest).
 */
const openExternal = (): void => {
  if (!pageUrl.value) return;
  window.open(pageUrl.value, '_blank', 'noopener,noreferrer');
};

/** A few one-click targets for the empty state (the address bar takes any URL). */
const QUICK_LINKS: ReadonlyArray<{ label: string; url: string }> = [
  { label: 'GitHub', url: 'https://github.com' },
  { label: 'MDN', url: 'https://developer.mozilla.org' },
  { label: 'localhost:8080', url: 'http://127.0.0.1:8080' }
];

const pageUrl = computed(() => store.browserFor(stateKey.value).url);
/** CDP mode reads the page's OWN history (the server's answer); iframe mode
 *  walks the panel's client-side list. */
const canBack = computed(() =>
  cdp.value ? store.browserFor(stateKey.value).serverCanBack : store.canGoBack(stateKey.value)
);
const canForward = computed(() =>
  cdp.value ? store.browserFor(stateKey.value).serverCanForward : store.canGoForward(stateKey.value)
);
/** The address bar mirrors the page, but only after a navigation settles — a
 *  half-typed URL must not be overwritten while the user is typing. */
const address = ref(pageUrl.value);
watch(pageUrl, next => {
  address.value = next;
});
/** Bumped on a reload: the iframe re-mounts on a new key (an `src` set to the
 *  same URL is a no-op for the browser). */
const frameKey = ref(0);
/**
 * A navigation request is in flight (Go button spinner). CDP mode clears it on
 * the next `page` frame (or an error); iframe mode clears it on the next tick
 * (the store's URL change is synchronous). A timeout bounds a server that never
 * answers, so the button cannot spin forever.
 */
const navigating = ref(false);
let navTimer: ReturnType<typeof setTimeout> | null = null;

/** Arm the spinner and its fallback release. */
function beginNavigate(): void {
  navigating.value = true;
  if (navTimer) clearTimeout(navTimer);
  navTimer = setTimeout(() => {
    navTimer = null;
    navigating.value = false;
  }, 10000);
}

/** Release the spinner (page frame / error / unmount). */
function endNavigate(): void {
  navigating.value = false;
  if (navTimer) {
    clearTimeout(navTimer);
    navTimer = null;
  }
}

/** Navigate to what the address bar holds (CDP mode sends it over the channel). */
const go = (): void => {
  if (cdp.value) {
    // Before the CDP socket is up there is no channel to send on; keep the
    // button inert instead of starting a spinner nothing will clear.
    if (!channel) return;
    beginNavigate();
    channel.send({ event: 'nav', url: normalizeUrl(address.value) });
    return;
  }
  beginNavigate();
  store.navigate(stateKey.value, address.value);
  void nextTick(endNavigate);
};

/** Whether the address bar's history dropdown is open. */
const historyOpen = ref(false);
let historyBlurTimer: ReturnType<typeof setTimeout> | null = null;

/**
 * Close the dropdown shortly after the address bar loses focus: the delay lets
 * a click on an entry land (the entry also suppresses the blur, belt and
 * braces).
 */
const closeHistorySoon = (): void => {
  if (historyBlurTimer) clearTimeout(historyBlurTimer);
  historyBlurTimer = setTimeout(() => {
    historyBlurTimer = null;
    historyOpen.value = false;
  }, 150);
};

/**
 * Navigate to a history entry.
 * @param url
 */
const onHistorySelect = (url: string): void => {
  historyOpen.value = false;
  address.value = url;
  go();
};
/** Re-enter the current URL (the panel's Refresh). */
const reload = (): void => {
  if (cdp.value) {
    channel?.send({ event: 'reload' });
    return;
  }
  frameKey.value += 1;
};
/**
 * Jump to one of the empty state's quick links.
 * @param url
 */
const quickLink = (url: string): void => {
  address.value = url;
  go();
};
</script>
