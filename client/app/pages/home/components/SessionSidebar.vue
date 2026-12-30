<template>
  <!-- Left side - data-driven navigation shell (UI upgrade S1).
       The column chrome (width / resize / collapse) lives here; the body is a
       nav-registry component kept alive so each panel preserves its own state. -->
  <div
    :class="[
      'relative h-full overflow-hidden transition-all duration-300',
      collapsed
        ? 'w-0 border-r-0'
        : 'shrink-0 border-r border-solid border-gray-light bg-transparent dark:border-gray-dark dark:bg-transparent'
    ]"
    :style="{ width: collapsed ? '0px' : displayWidth + 'px' }"
    :inert="collapsed"
    @keydown.esc="closeDrawer"
    data-test="session-sidebar">
    <!-- Desktop window drag region flush with the custom title bar.
         The left column is full height, so its top `TITLEBAR_HEIGHT` px must
         also drag the window — otherwise the top-left corner of the title bar
         feels dead compared to a system title bar (TitleBar.vue starts at the
         left column's right edge). The narrow-screen back button and the resize
         handle sit above this strip so they stay clickable. -->
    <div
      class="absolute left-0 right-2 top-0 z-20"
      :style="{ height: TITLEBAR_HEIGHT_CSS }"
      data-tauri-drag-region
      data-test="sidebar-drag-region" />
    <div
      v-if="!collapsed && extraWidth <= 0"
      class="absolute right-0 top-0 z-30 flex h-full w-1 cursor-col-resize"
      :class="{ 'bg-gray-400/20': resizing }"
      role="separator"
      aria-orientation="vertical"
      :aria-label="t('sidebar.resize')"
      :title="t('sidebar.resize')"
      data-test="session-sidebar-resize"
      @pointerdown="startResize" />
    <!-- The resize grip's decorative pill is intentionally omitted so the
         edge-hugging session scrollbar stays visually clean; the whole strip
         remains draggable and highlights while resizing. -->
    <div
      class="flex flex-col px-4 h-full"
      :style="{ width: displayWidth + 'px' }">
      <!-- LOGO area -->
      <div
        class="flex items-center h-15 text-xl"
        data-test="sidebar-title-row">
        <span class="truncate">{{ t('chatBox.defaultAiName') }}</span>
        <button
          type="button"
          class="wb-nav-back relative z-30"
          :aria-label="t('workbench.back')"
          @click="collapsed = true">
          <WorkbenchIcon name="back" />
        </button>
      </div>
      <!-- Navigation icon row: data-driven from the nav registry. -->
      <div
        class="nav-icons flex shrink-0 gap-1 px-2 py-1 overflow-x-auto"
        data-test="nav-icons">
        <button
          v-for="item in visibleNavItems"
          :key="item.id"
          type="button"
          class="relative flex items-center justify-center w-8 h-8 rounded transition-colors"
          :class="
            item.id === nav.activeId
              ? 'bg-theme-main/10 text-theme-main'
              : 'text-gray-400 dark:text-gray-500 hover:bg-gray-100 dark:hover:bg-gray-800'
          "
          :aria-pressed="item.id === nav.activeId"
          :title="t(item.labelKey)"
          :aria-label="t(item.labelKey)"
          :data-test="`nav-${item.id}`"
          @click="onNavActivate(item)">
          <WorkbenchIcon
            v-if="workbenchIcons[item.id]"
            :name="item.id" /><NavIcon
            v-else
            :icon="item.icon" /><span class="truncate max-w-full">{{ t(item.labelKey) }}</span>
          <!-- Experimental functions wear a small flask so the marker explains
               the confirmation dialog before the first click. -->
          <span
            v-if="item.experimental"
            class="absolute -bottom-0.5 -right-0.5 text-[9px] text-amber-500"
            data-test="nav-experimental"
            aria-hidden="true">
            <i class="pi pi-flask" />
          </span>
          <span
            v-if="item.badge && item.badge() > 0"
            class="absolute -top-0.5 -right-0.5 min-w-4 h-4 px-1 rounded-full bg-red-500 text-white text-[10px] leading-4 text-center"
            data-test="nav-badge"
            >{{ item.badge() }}</span
          >
        </button>
      </div>
      <!-- Nav content: KeepAlive preserves scroll/filter state across switches. -->
      <div
        class="nav-content flex min-h-0 flex-1 flex-col"
        data-test="nav-content">
        <KeepAlive :max="5">
          <component
            :is="nav.activeItem.component ?? NotImplementedPanel"
            v-if="nav.activeItem"
            :key="nav.activeId"
            v-model:current-session-id="currentSessionId"
            :extra-width="extraWidth" />
        </KeepAlive>
      </div>
    </div>
    <!-- Experimental-feature confirmation: the first activation of a marked item
         asks before swapping the column; the acknowledgement persists per item. -->
    <Dialog
      v-model:visible="showExperimentalDialog"
      modal
      :header="t('experimental.title')"
      :style="{ width: '26rem' }"
      data-test="experimental-dialog">
      <p
        class="wb-dialog-start m-0 text-sm leading-relaxed"
        tabindex="-1"
        autofocus>
        {{ t('experimental.message', { feature: pendingExperimentalLabel }) }}
      </p>
      <template #footer>
        <Button
          :label="t('experimental.cancel')"
          severity="secondary"
          text
          data-test="experimental-cancel"
          @click="cancelExperimental" />
        <Button
          :label="t('experimental.continue')"
          data-test="experimental-continue"
          @click="confirmExperimental" />
      </template>
    </Dialog>
  </div>
</template>

<script lang="ts">
/**
 * Re-exported for the shell/preset-dialog consumers that import it from this
 * module. The implementation lives in a plain module so the session-list panel
 * can use it without a circular import (see session-character.ts).
 */
export { ensureSessionCharacter } from './session-character';
</script>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch, watchEffect } from 'vue';
import { useI18n } from 'vue-i18n';
import { RIGHT_SIDEBAR_MIN_WIDTH, useRightSidebarStore } from '@/stores/right-sidebar';
import { useSidebarWidthStore } from '@/stores/sidebar-width';
import { useNavStore, type NavItem } from '@/stores/nav';
import WorkbenchIcon from '~/components/WorkbenchIcon.vue';
import { workbenchIcons } from '~/common/workbench-icons';
import { TITLEBAR_HEIGHT_CSS } from '~/common/titlebar';
import NavIcon from './nav/NavIcon.vue';
import NotImplementedPanel from '@/components/NotImplementedPanel.vue';

const { t } = useI18n();
const nav = useNavStore();
// The project-files panel is opened from the conversation toolbar's folder
// button, not from a left-rail icon. Keep `files` in the registry (so the
// toolbar can activate it and FilesPanel still renders) but hide its icon.
const visibleNavItems = computed(() => nav.items.filter(item => item.id !== 'files'));

/** Experimental confirmation dialog + the item whose activation is waiting. */
const showExperimentalDialog = ref(false);
const pendingNavId = ref<string | null>(null);
const pendingExperimentalLabel = computed(() => {
  const item = nav.items.find(candidate => candidate.id === pendingNavId.value);
  return item ? t(item.labelKey) : '';
});

/**
 * Whether the user already accepted an experimental item's warning.
 * A disabled/corrupt localStorage (private mode) reports NOT acknowledged, so
 * the dialog shows once per page load instead of silently skipping it.
 * @param id
 */
function experimentalAcknowledged(id: string): boolean {
  try {
    return localStorage.getItem(`experimental:${id}:dismissed`) === '1';
  } catch {
    return false;
  }
}

function onNavActivate(item: NavItem): void {
  if (item.experimental && !experimentalAcknowledged(item.id)) {
    pendingNavId.value = item.id;
    showExperimentalDialog.value = true;
    return;
  }
  nav.activate(item.id);
}

function closeExperimentalDialog(): void {
  showExperimentalDialog.value = false;
  pendingNavId.value = null;
}

function confirmExperimental(): void {
  if (pendingNavId.value) {
    try {
      localStorage.setItem(`experimental:${pendingNavId.value}:dismissed`, '1');
    } catch {
      // Private mode: the acknowledgement lasts for this page load only.
    }
    nav.activate(pendingNavId.value);
  }
  closeExperimentalDialog();
}

function cancelExperimental(): void {
  closeExperimentalDialog();
}

const collapsed = defineModel<boolean>('collapsed', { default: false });
function closeDrawer(event: KeyboardEvent) {
  if (!event.isComposing && !event.defaultPrevented && window.innerWidth < 760) collapsed.value = true;
}
const currentSessionId = defineModel<string | undefined>('currentSessionId');
const props = withDefaults(defineProps<{ extraWidth?: number }>(), { extraWidth: 0 });

const sidebarWidthStore = useSidebarWidthStore();
const sidebarWidth = computed(() => sidebarWidthStore.width);
const displayWidth = computed(() => sidebarWidth.value + Math.max(0, props.extraWidth));
// One CSS variable drives both the sidebar width and the titlebar's left edge,
// so high-frequency dragging updates both in a single frame with no drift.
watchEffect(() => {
  document.documentElement.style.setProperty('--sidebar-frame', (collapsed.value ? 0 : displayWidth.value) + 'px');
});
const rightSidebar = useRightSidebarStore();
const shellReservedWidth = computed(() => 320 + (rightSidebar.collapsed ? 0 : RIGHT_SIDEBAR_MIN_WIDTH));

const resizing = ref(false);
watch(resizing, active => document.documentElement.toggleAttribute('data-resizing', active));
let resizeStartX = 0;
let resizeStartWidth = 0;

const onResizeMove = (event: PointerEvent) => {
  if (!resizing.value) return;
  sidebarWidthStore.setWidth(
    resizeStartWidth + (event.clientX - resizeStartX),
    window.innerWidth,
    shellReservedWidth.value
  );
};
const stopResize = () => {
  if (!resizing.value) return;
  resizing.value = false;
  window.removeEventListener('pointermove', onResizeMove);
  window.removeEventListener('pointerup', stopResize);
  window.removeEventListener('pointercancel', stopResize);
};
const startResize = (event: PointerEvent) => {
  resizing.value = true;
  resizeStartX = event.clientX;
  resizeStartWidth = sidebarWidth.value;
  window.addEventListener('pointermove', onResizeMove);
  window.addEventListener('pointerup', stopResize);
  window.addEventListener('pointercancel', stopResize);
  event.preventDefault();
};
const fitWidthToViewport = () => sidebarWidthStore.fitToViewport(window.innerWidth, shellReservedWidth.value);

onMounted(() => {
  fitWidthToViewport();
  window.addEventListener('resize', fitWidthToViewport);
});
onBeforeUnmount(() => {
  stopResize();
  window.removeEventListener('resize', fitWidthToViewport);
  document.documentElement.style.removeProperty('--sidebar-frame');
  document.documentElement.removeAttribute('data-resizing');
});
</script>
