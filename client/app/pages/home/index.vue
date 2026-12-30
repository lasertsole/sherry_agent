<template>
  <div
    class="relative w-full h-full flex text-theme-main"
    :class="{ 'show-navigation': !isSidebarCollapsed && !chatFloat.floating }"
    :style="[chatBackgroundStyle, { '--frame-offset': titlebarInset + 'px' }]">
    <!-- Background overlay layer: light mode = white / dark mode = black; opacity is controlled
         by the slider in the "Background Image" tab — the higher it goes, the more the photo is
         washed out toward pure white/pure black until fully obscured. Placed beneath the content
         (pointer-events-none so it does not intercept interactions), and the background image is
         layered over the root container's background, so the content below still sits on top and
         remains selectable. -->
    <div
      v-if="backgroundOpacity > 0"
      class="absolute inset-0 pointer-events-none"
      :style="chatBackgroundOverlayStyle" />
    <!-- Left side - history area (session list sidebar): a standalone component whose
         state/logic has been extracted along with the component.
         The collapsed state is controlled by the parent toolbar button (two-way sync via
         v-model:collapsed); the current session id is two-way synced from the parent via
         v-model:current-session-id (the parent uses it to load the character snapshot). -->
    <SessionSidebar
      :style="{ '--frame-offset': titlebarInset + 'px' }"
      v-model:collapsed="isSidebarCollapsed"
      v-model:current-session-id="currentSessionId"
      :extra-width="sideExtra.left" />

    <!-- Middle + right content, pushed below the custom title bar (desktop
         only). The LEFT column stays full height: the title bar starts at its
         right edge and never covers it. The padding lives on this wrapper (not
         on the middle column) so the docked conversation and the right sidebar
         share the same top edge; the floating conversation is `fixed` and gets
         its own title-bar clearance from the float geometry instead. -->
    <div
      class="flex min-w-0 flex-1 flex-col"
      data-test="content-shell"
      :style="{ paddingTop: `${titlebarInset}px` }">
      <div class="flex min-h-0 flex-1 flex-row">
        <!-- Right side - session main area -->
        <!-- The conversation keeps TWO floors: 320px absolute (a message row needs
         it) and 35% of the viewport (on a large display it keeps its share
         instead of shrinking to the absolute floor while the side panels eat the
         rest). `max()` applies both; `common/layout.ts` holds the numbers
         because the right column's drag ceiling must agree with them.
         FLOATING: the same node becomes a fixed window inside the shell
         (`fixed` must REPLACE `relative` — same-specificity position utilities);
         the middle column then takes no flex width and the two side columns
         share the freed space (see sideExtra). minWidth must be 0 or the 35%
         floor would win over the computed window width. z-50 puts the window
         ABOVE the right sidebar's maximized overlay (z-40), so it stays visible
         while that panel covers the shell. -->
        <div
          ref="middleColumnRef"
          data-test="chat-column"
          :data-presentation="chatFloat.floating ? 'floating' : 'docked'"
          :class="[
            'flex flex-col h-full',
            chatFloat.floating
              ? [
                  'fixed z-50 rounded-xl border border-solid border-gray-light bg-white shadow-2xl dark:border-gray-dark dark:bg-[#181820]',
                  draggingFloat || resizingFloat ? 'select-none transition-none' : 'transition-all duration-150'
                ]
              : 'relative flex-1 bg-transparent dark:bg-transparent'
          ]"
          :style="middleColumnStyle">
          <!-- Floating header: the drag handle + the explicit restore button. Only
           the window has it; in the docked layout the toolbar below is the
           top edge. Dragging is ignored when the pointer starts on a control.
           Hidden in the input-only bar (collapsed by dragging the lower bound). -->
          <div
            v-if="chatFloat.floating && !collapsedView"
            class="flex shrink-0 items-center gap-2 border-b border-solid border-gray-light px-3 h-9 dark:border-gray-dark"
            :class="draggingFloat ? 'cursor-grabbing' : 'cursor-grab'"
            data-test="chat-float-header"
            role="button"
            tabindex="0"
            :aria-label="t('chatFloat.dragHint')"
            :title="t('chatFloat.dragHint')"
            @pointerdown="startFloatDrag"
            @pointermove="moveFloatDrag"
            @pointerup="endFloatDrag"
            @pointercancel="cancelFloatDrag">
            <i
              class="pi pi-bars text-xs text-gray-500 dark:text-gray-400"
              aria-hidden="true" />
            <span class="truncate text-xs text-gray-500 dark:text-gray-400">{{ t('chatFloat.title') }}</span>
            <span class="flex-1" />
            <Button
              v-if="composerDockHeight > 0"
              size="small"
              text
              icon="pi pi-chevron-down"
              :label="t('chatFloat.collapse')"
              data-test="chat-float-collapse"
              @pointerdown.stop
              @click="collapseChatFloat" />
            <Button
              size="small"
              text
              :label="t('chatFloat.restore')"
              data-test="chat-float-restore"
              @pointerdown.stop
              @click="dockChatFloat" />
          </div>
          <!-- Input-only bar: no header/toolbar, just the composer. A visible pill
           just above the bar is the one-click way back to the normal window. -->
          <button
            v-if="chatFloat.floating && collapsedView"
            type="button"
            class="absolute -top-8 right-3 z-20 flex h-7 items-center gap-1 rounded-md border border-solid border-gray-light bg-white px-2 text-xs text-gray-600 shadow-sm transition-colors hover:text-theme-main dark:border-gray-dark dark:bg-[#181820] dark:text-gray-300"
            data-test="chat-float-expand"
            :title="t('chatFloat.expand')"
            :aria-label="t('chatFloat.expand')"
            @pointerdown.stop
            @click="expandChatFloat">
            <i
              class="pi pi-chevron-up text-[10px]"
              aria-hidden="true" />
            <span>{{ t('chatFloat.expand') }}</span>
          </button>
          <!-- Resize edges: left/right adjust the width, bottom sets the height and
           snaps into the input-only bar when dragged to the lower bound. Thin
           and translucent so they never cover the composer's controls. -->
          <div
            v-if="chatFloat.floating"
            class="absolute left-0 top-1/2 z-20 h-10 w-1.5 -translate-y-1/2 cursor-ew-resize rounded-full bg-gray-400/30 hover:bg-gray-400/60"
            data-test="chat-float-resize-left"
            role="separator"
            aria-orientation="vertical"
            :aria-label="t('chatFloat.resize')"
            :title="t('chatFloat.resize')"
            @pointerdown="event => startFloatResize(event, 'left')"
            @pointermove="moveFloatResize"
            @pointerup="endFloatResize"
            @pointercancel="cancelFloatResize" />
          <div
            v-if="chatFloat.floating"
            class="absolute right-0 top-1/2 z-20 h-10 w-1.5 -translate-y-1/2 cursor-ew-resize rounded-full bg-gray-400/30 hover:bg-gray-400/60"
            data-test="chat-float-resize-right"
            role="separator"
            aria-orientation="vertical"
            :aria-label="t('chatFloat.resize')"
            :title="t('chatFloat.resize')"
            @pointerdown="event => startFloatResize(event, 'right')"
            @pointermove="moveFloatResize"
            @pointerup="endFloatResize"
            @pointercancel="cancelFloatResize" />
          <div
            v-if="chatFloat.floating"
            class="absolute bottom-0 left-1/2 z-20 h-1.5 w-10 -translate-x-1/2 cursor-ns-resize rounded-full bg-gray-400/30 hover:bg-gray-400/60"
            data-test="chat-float-resize-bottom"
            role="separator"
            aria-orientation="horizontal"
            :aria-label="t('chatFloat.resize')"
            :title="t('chatFloat.resize')"
            @pointerdown="event => startFloatResize(event, 'bottom')"
            @pointermove="moveFloatResize"
            @pointerup="endFloatResize"
            @pointercancel="cancelFloatResize" />
          <!-- Top toolbar: flex with space-between alignment. The collapse/expand history button
           sits on the left; all other function buttons are on the right.
           The button is always visible (after collapsing, the sidebar retracts and this button
           stays in the top-left corner of the session area so it can be expanded again). -->
          <!-- Keep both collapse buttons, command search and settings accessible in a narrow column. -->
          <div
            v-if="!collapsedView"
            class="workbar @container flex items-center justify-between box-border border-b border-solid border-gray-light dark:border-gray-dark p-3 h-15">
            <!-- Left: collapse/expand the sidebar, then the body switch
             (sessions ↔ project files) -->
            <div
              class="flex items-center gap-1"
              data-test="toolbar-left">
              <!-- The left column's collapse toggle. Hidden while the chat floats:
               the window owns its restore control, and Ctrl+B still closes it. -->
              <Button
                v-if="!chatFloat.floating"
                :icon="isSidebarCollapsed ? 'pi pi-angle-double-right' : 'pi pi-angle-double-left'"
                :title="isSidebarCollapsed ? t('toolbar.expandSidebar') : t('toolbar.collapseSidebar')"
                :aria-label="isSidebarCollapsed ? t('toolbar.expandSidebar') : t('toolbar.collapseSidebar')"
                variant="text"
                class="text-theme-main"
                @click="toggleSidebar" />
              <!-- Float / restore the conversation column. The button is a toggle:
               docked → pop the middle column out; floating → put it back. -->
              <Button
                v-if="canFloatChat"
                :icon="chatFloat.floating ? 'pi pi-window-minimize' : 'pi pi-window-maximize'"
                :title="chatFloat.floating ? t('toolbar.restoreChat') : t('toolbar.floatChat')"
                :aria-label="chatFloat.floating ? t('toolbar.restoreChat') : t('toolbar.floatChat')"
                :aria-pressed="chatFloat.floating"
                variant="text"
                data-test="chat-float"
                :class="[
                  chatFloat.floating
                    ? 'bg-theme-main/10 text-theme-main'
                    : 'text-gray-500 dark:text-gray-400 hover:bg-gray-100 dark:hover:bg-gray-800'
                ]"
                @click="toggleChatFloat" />
              <Button
                v-if="canShowProjectFiles"
                :icon="showFiles ? 'pi pi-folder-open' : 'pi pi-folder'"
                :title="showFiles ? t('toolbar.sessionList') : t('toolbar.projectFiles')"
                :aria-label="showFiles ? t('toolbar.sessionList') : t('toolbar.projectFiles')"
                :aria-pressed="showFiles"
                variant="text"
                :class="[
                  showFiles
                    ? 'bg-theme-main/10 text-theme-main'
                    : 'text-gray-500 dark:text-gray-400 hover:bg-gray-100 dark:hover:bg-gray-800',
                  '@max-[300px]:hidden!'
                ]"
                @click="toggleSidebarBodyWithHint" />
              <TenantSwitcher /><span class="location truncate text-sm font-semibold">{{
                t(openSessionId ? 'nav.chat' : 'workbench.home')
              }}</span>
            </div>
            <!-- Right: the function button area. Theme switching lives only inside
                 the settings menu Dialog below (light / dark / system); the toolbar
                 intentionally carries no theme toggle. -->
            <div
              class="flex items-center gap-3"
              data-test="toolbar-right">
              <div class="flex justify-end items-center gap-1">
                <button
                  type="button"
                  class="wb-command"
                  :aria-label="t('workbench.search')"
                  :title="t('workbench.search')"
                  @click="openCommandPalette">
                  <WorkbenchIcon
                    name="search"
                    :size="16" /><span>{{ t('shortcuts.commandPalette') }}</span
                  ><kbd v-if="paletteKeys">{{ paletteKeys }}</kbd>
                </button>
                <!-- Notification entry: 🔔 bell icon + red badge with the unread/merged
                 count. It lives on the RIGHT now — among the tools, where the rest of
                 the shell's entries are; clicking opens the notification TAB (Global)
                 and clears the badge. -->
                <div class="relative flex items-center @max-[300px]:hidden!">
                  <Button
                    icon="pi pi-bell"
                    :title="t('toolbar.notification')"
                    :aria-label="t('toolbar.notification')"
                    variant="text"
                    @click="handleOperate('headerBar', 'notification')" />
                  <span
                    v-if="notifications.unreadCount > 0"
                    class="absolute -top-0.5 -right-0.5 flex min-w-[18px] h-[18px] items-center justify-center rounded-full px-1 text-[10px] leading-none font-medium text-white bg-red-500"
                    :title="t('toolbar.notification')">
                    {{ notifications.unreadCount > 99 ? '99+' : notifications.unreadCount }}
                  </span>
                </div>
                <!-- Session-scoped critical entries (preset role and high-risk guard)
                 live in Menu → Current session under the shared "Workspace" category
                 instead of cluttering this top bar. -->
                <!-- Toolbox: the hammer button. Three working surfaces that are not
                 settings — the browser, the user's terminal and the whiteboard
                 — open as tabs in the session group (see toolboxTools). -->
                <Button
                  icon="pi pi-hammer"
                  :title="t('toolbar.toolbox')"
                  :aria-label="t('toolbar.toolbox')"
                  variant="text"
                  class="@max-[300px]:hidden!"
                  data-test="toolbox-button"
                  @click="isToolboxOpen = true" />
                <Button
                  data-test="workbench-menu"
                  icon="pi pi-th-large"
                  :title="t('toolbar.settingsMenu')"
                  :aria-label="t('toolbar.settingsMenu')"
                  variant="text"
                  @click="isSettingsMenuOpen = true" />
                <!-- Right sidebar toggle: mirrors the left sidebar's collapse button,
                 sitting at the far right of the toolbar (the sidebar it controls
                 is the rightmost region of the shell). Hidden while the chat
                 floats — the toolbar belongs to the window then, and its side
                 columns are already laid out around it. -->
                <Button
                  v-if="!chatFloat.floating"
                  :icon="isRightSidebarCollapsed ? 'pi pi-angle-double-left' : 'pi pi-angle-double-right'"
                  :title="isRightSidebarCollapsed ? t('toolbar.expandSidebar') : t('toolbar.collapseSidebar')"
                  :aria-label="isRightSidebarCollapsed ? t('toolbar.expandSidebar') : t('toolbar.collapseSidebar')"
                  variant="text"
                  @click="toggleRightSidebar" />
              </div>
            </div>
          </div>

          <!-- Toolbox: the same dialog shape as the settings menu, with the two
           working surfaces. Two entries share the grid, so each block is wider
           instead of a four-wide row of one. -->
          <Dialog
            v-model:visible="isToolboxOpen"
            :header="t('toolbar.toolbox')"
            :modal="true"
            :closable="true"
            class="w-[min(92vw,560px)]"
            data-test="toolbox-dialog">
            <div
              class="wb-tools wb-dialog-start"
              tabindex="-1"
              autofocus>
              <button
                v-for="tool in toolboxTools"
                :key="tool.event"
                type="button"
                class="wb-tool"
                :title="t(tool.title ?? tool.toolName)"
                :data-test="`toolbox-${tool.event}`"
                @click="handleToolboxSelect(tool.event)">
                <WorkbenchIcon
                  :name="tool.event"
                  :size="20" />
                <span class="text-sm">{{ t(tool.toolName) }}</span>
              </button>
            </div>
          </Dialog>

          <!-- Group menu entries by purpose while keeping one dispatcher. -->
          <Dialog
            v-model:visible="isSettingsMenuOpen"
            :header="t('toolbar.settingsMenu')"
            :modal="true"
            :closable="true"
            class="w-[min(92vw,680px)]">
            <div
              class="wb-themes wb-dialog-start"
              tabindex="-1"
              autofocus>
              <button
                v-for="theme in ['light', 'dark', 'system']"
                :key="theme"
                :aria-pressed="colorMode.preference === theme"
                @click="uiStore.setTheme(theme)">
                <WorkbenchIcon
                  v-if="theme !== 'system'"
                  :name="theme" />{{ t(`workbench.${theme}`) }}
              </button>
            </div>
            <!-- Scope tabs mirroring the right sidebar's Current-session / Global pills;
                 both share the category vocabulary, Current session holds the session-critical entries. -->
            <div
              class="mt-3 mb-1 flex w-fit shrink-0 items-center gap-0.5 rounded-full border border-solid border-gray-200/80 bg-gray-100/80 p-0.5 dark:border-gray-700/80 dark:bg-gray-800/80"
              data-test="settings-menu-scope-tabs">
              <button
                v-for="scope in MENU_SCOPES"
                :key="scope"
                type="button"
                class="h-6 rounded-full px-2.5 text-xs whitespace-nowrap transition-all duration-300"
                :class="
                  scope === settingsScope
                    ? 'bg-white font-medium text-theme-main shadow-sm dark:bg-[#2a2a36]'
                    : 'text-gray-500 hover:text-theme-main dark:text-gray-400'
                "
                :aria-pressed="scope === settingsScope"
                :data-test="`settings-menu-scope-tab-${scope}`"
                @click="settingsScope = scope">
                {{ t(`rightSidebar.scopes.${scope}`) }}
              </button>
            </div>
            <template v-if="settingsScope === 'global'">
              <section
                v-for="section in sections"
                :key="section.name"
                class="wb-category">
                <h3>{{ t(`workbench.${section.name}`) }}</h3>
                <div class="wb-tools">
                  <button
                    v-for="tool in section.tools"
                    :key="tool.event"
                    type="button"
                    class="wb-tool"
                    :title="t(tool.title ?? tool.toolName)"
                    :data-test="`settings-menu-${tool.event}`"
                    @click="handleMenuSelect(tool.event)">
                    <WorkbenchIcon
                      :name="tool.event"
                      :size="20" />
                    <span class="text-sm">{{ t(tool.toolName) }}</span>
                  </button>
                </div>
              </section>
            </template>
            <template v-else>
              <template v-if="currentSessionId">
                <section class="wb-category">
                  <h3>{{ t('workbench.tools') }}</h3>
                  <div class="wb-tools">
                    <SessionPresetButton
                      :session-id="currentSessionId"
                      @select="isSettingsMenuOpen = false" />
                    <button
                      type="button"
                      class="wb-tool"
                      :title="t('toolbar.highRiskGuard')"
                      data-test="settings-menu-highRiskGuard"
                      @click="handleSessionMenuSelect('highRiskGuard')">
                      <WorkbenchIcon
                        name="highRiskGuard"
                        :size="20" />
                      <span class="text-sm">{{ t('toolbar.highRiskGuard') }}</span>
                    </button>
                  </div>
                </section>
              </template>
              <div
                v-else
                class="flex min-h-32 items-center justify-center text-sm text-gray-400 dark:text-gray-500"
                data-test="settings-menu-session-empty">
                {{ t('rightSidebar.selectSessionFirst') }}
              </div>
            </template>
          </Dialog>
          <!-- Session main area: each session is rendered by [sid].vue. Using route.params.sid as
           the page-key gives each session its own KeepAlive cache slot, so switching restores its
           draft/scroll/streaming/HITL state exactly as it was.
           `max` cap: when there are more than N cache slots, KeepAlive evicts the
           least-recently-visited slot by LRU, preventing unbounded growth from deleted inactive
           sessions (their page-key is no longer referenced by the route, but the slot still
           lingers in memory). -->
          <div class="flex flex-1 min-h-0">
            <div class="flex-1 min-w-0 min-h-0">
              <WorkspaceStart
                v-if="!openSessionId"
                :shortcut="paletteKeys"
                @search="openCommandPalette"
                @run="action => (action === 'start' ? newSession.openDialog() : handleMenuSelect(action))" />
              <NuxtPage
                :page-key="resolvePageKey"
                :keepalive="{ max: KEEP_ALIVE_MAX }" />
            </div>
          </div>
        </div>

        <!-- Collapsible right sidebar (viewer + tool tabs). It is a full-height column of
         the shell row, exactly like the left session sidebar, so opening it narrows the
         toolbar above the session area instead of sliding in under it — and, living
         outside the KeepAlive'd session page, its tabs survive session switches. -->
        <RightSidebar
          :session-id="openSessionId"
          :extra-width="sideExtra.right"
          @saved="loadCharacter"
          @close-tab="handleCloseRightTab" />
      </div>
    </div>

    <!-- Every toolbar / settings-menu entry is a right-sidebar tab (see dialogs.ts), so
         the panels mount and unmount with their tab; the notification badge keeps counting
         because its state lives in the notification STORE, not in the panel. -->

    <!-- Mandatory preset choice for New Chat: a session is created only after a
         preset is picked and applied (persona files + character). Owned by the
         shell so every entry point (left sidebar, chat empty state, toolbar
         command) shares one dialog and one creation path. -->
    <NewSessionPresetDialog v-model:visible="newSession.dialogOpen" />
    <!-- First-run tour. Skip hands the user the ordinary preset dialog. -->
    <OnboardingDialog
      v-model:visible="onboardingVisible"
      @skip="newSession.openDialog()" />

    <!-- Ctrl+K command palette: one entry point over the menu grid, the toolbox,
         recent sessions and the skill index. It lives in the shell (not in a
         session page) so the shortcut works everywhere under /home, and its rows
         come from the command registry — never from this template. -->
    <CommandPalette
      v-model:visible="commandPaletteOpen"
      :context-actions="sessionActions"
      @open-tab="kind => rightSidebarStore.openTab(kind)" />
  </div>
</template>

<script lang="ts" setup>
// Page-level error capture: runtime errors from all descendant components on this page
// (sidebar/toolbar/each dialog, plus child route pages without their own capture)
// → logUtil logging + global toast; returning false stops further upward propagation
// (shared errorCaptured factory pattern)
useErrorCaptured();

// components
import WorkbenchIcon from '~/components/WorkbenchIcon.vue';
import WorkspaceStart from './components/WorkspaceStart.vue';

import SessionSidebar from './components/SessionSidebar.vue';
import RightSidebar from './components/RightSidebar.vue';
// eslint-disable-next-line @typescript-eslint/no-restricted-imports
import { detachSideChatSession } from '~/composables/use-side-chat';
import type { RightSidebarTab } from '~/stores/right-sidebar';
import { useNavStore } from '~/stores/nav';
import { useChatFloatShell } from './use-chat-float-shell';
import NewSessionPresetDialog from './components/NewSessionPresetDialog.vue';
import OnboardingDialog from '~/components/OnboardingDialog.vue';
import CommandPalette from '~/components/CommandPalette.vue';
import SessionPresetButton from './components/SessionPresetButton.vue';
import { ensureSessionCharacter } from './components/SessionSidebar.vue';
// function
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { storeToRefs } from 'pinia';
import { useChatBackgroundStore } from '~/stores/chat-background';
import {} from '@/common/floating-window';
import { headerTools, toolboxTools } from './config';
import TenantSwitcher from '~/components/TenantSwitcher.vue';
import { buildHomeToolbarCommands, type HomeToolbarContext } from './dialogs';
import { buildNotificationCommandEntries, buildSessionCommandEntries, buildToolbarCommandEntries } from './commands';

const { t, locale } = useI18n();

/** Global chat area background image: bound to the root container (fills the entire window, including the left session list) */
const chatBackgroundStore = useChatBackgroundStore();
const { backgroundOpacity, chatBackgroundStyle, chatBackgroundOverlayStyle } = storeToRefs(chatBackgroundStore);

/**
 * KeepAlive cache slot cap (LRU).
 *
 * When deleting an **inactive** session: the server-side `clearSession` and the Dexie character
 * snapshot are both cleaned up, but that session's KeepAlive cache slot is not explicitly
 * removed (only when the deleted session is the currently active one does the slot get
 * destroyed along with leaving the `[sid].vue` route via `router.push('/home')`).
 * These leftover slots stay resident in memory and accumulate without bound if uncapped.
 * `max` makes KeepAlive evict the least-recently-visited session by LRU once the slots exceed
 * this number, fundamentally preventing runaway memory growth (does not affect the
 * restore-by-sid semantics; an evicted session is rebuilt on its next visit).
 */
const KEEP_ALIVE_MAX = 20;

/**
 * Compute the KeepAlive page-key for a given route.
 * The standalone tasks page uses its own slot to avoid its KeepAlive state clobbering the chat
 * page's (and vice versa); all other routes (chat page / home) uniformly use the session id as
 * the key.
 * @param route
 * @param route.path
 * @param route.params
 */
const resolvePageKey = (route: { path: string; params: Record<string, unknown> }) => {
  const sid = String(route.params.sid ?? 'root');
  return route.path.includes('/tasks/') ? `tasks-${sid}` : sid;
};

/**
 * Notification state: the badge reads the shared store, whose subscription keeps
 * counting while the notification tab is closed (registered below).
 */
const notifications = useNotificationStore();
/** Web-search store: its socket listener (the Tavily downgrade → notification) is
 *  registered here, once per app shell. */
const webSearchStore = useWebSearchStore();

/**
 * Toolbar command registry: event → command (every entry opens a right-sidebar tab).
 * `handleOperate` is a lookup, so a new toolbar entry only needs a registry row.
 */
const toolbarContext: HomeToolbarContext = {
  openRightTab: (kind, payload) =>
    payload ? rightSidebarStore.openTab(kind, payload) : rightSidebarStore.openTab(kind)
};
const toolbarCommands = buildHomeToolbarCommands(toolbarContext);

/** Global UI store (unified entry for sidebar collapse / settings menu / theme) */
const uiStore = useUiStore();
/** The shell's route: its `sid` param says which session the main area shows. */
const route = useRoute();
/** The session the main area shows (the route's `sid`). */
const openSessionId = computed(() => String(route.params.sid ?? ''));
provideSessionContext(openSessionId);

/** Left-sidebar navigation registry (UI upgrade S1). */
const navStore = useNavStore();
/** Whether the sidebar body shows the project file tree. */
const showFiles = computed(() => navStore.activeId === 'files');
/** Per-session project directory (hydrated below; the tree needs a bound root). */
const projectDirectoryStore = useProjectDirectoryStore();

/**
 * Whether the project-files button may appear.
 *
 * The tree it opens is session-scoped AND root-scoped: without an open session, or
 * without a project directory bound to it, there is nothing to show and nobody to
 * show it to — so the button is absent (not merely disabled), and the sidebar body
 * falls back to the session list so a persisted "files" state cannot strand the
 * sidebar on a tree the button can no longer leave.
 */
const canShowProjectFiles = computed(
  () => !!openSessionId.value && !!projectDirectoryStore.stateFor(openSessionId.value).directory
);
watch(
  canShowProjectFiles,
  available => {
    if (!available && navStore.activeId === 'files') navStore.activate('chat');
  },
  { immediate: true }
);

// The chip hydrates its own session, but the button must not depend on the chip
// having been opened: pull the binding as soon as the route names a session.
watch(
  openSessionId,
  sid => {
    if (sid) void projectDirectoryStore.hydrate(sid);
  },
  { immediate: true }
);

/** One-time flag: the narrow-screen hint below is shown once per browser. */
const SIDEBAR_FILES_HINT_KEY = 'sherry.sidebarFilesHintShown';

/**
 * Switch the left sidebar's body, hinting once that the sidebar can collapse.
 *
 * Entering files mode usually means opening a file next to it, and at 1280px the
 * fixed chrome (left 340 + right 420) squeezes the chat column hard — the plan's
 * fixed-chrome measurement. The hint costs one toast and is remembered locally.
 */
const toggleSidebarBodyWithHint = (): void => {
  // The working-directory body only exists in the docked column: put the chat
  // back first, otherwise the folder button looks like it did nothing.
  if (chatFloat.floating) dockChatFloat();
  navStore.activate(navStore.activeId === 'files' ? 'chat' : 'files');
  // Reveal the body being switched to: with the sidebar collapsed the click would
  // otherwise look like it did nothing (the folder is the most obvious case — you
  // ask for the project files and the tree has to appear).
  uiStore.sidebarCollapsed = false;
  if (navStore.activeId !== 'files') return;
  try {
    if (window.localStorage.getItem(SIDEBAR_FILES_HINT_KEY)) return;
    window.localStorage.setItem(SIDEBAR_FILES_HINT_KEY, '1');
  } catch {
    // Private mode / storage disabled: show it, the cost is one toast per click.
  }
  toastInfo(t('toolbar.projectFilesHint'), t('toolbar.projectFilesHintDetail'), 6000);
};

/** Whether the settings menu (nine-grid) is open (transient, not persisted) */
const { settingsMenuOpen: isSettingsMenuOpen } = storeToRefs(uiStore);
/** Scope tabs inside the settings menu, in the same order as the right sidebar. */
const MENU_SCOPES: ReadonlyArray<'session' | 'global'> = ['session', 'global'];
/** Active menu scope (global by default; current session is an empty placeholder). */
const settingsScope = ref<'session' | 'global'>('global');

/** Whether the left history sidebar is collapsed (expanded by default; persisted to localStorage and restored after refresh) */
const { sidebarCollapsed: isSidebarCollapsed } = storeToRefs(uiStore);

/** Right sidebar (viewer + tool tabs): collapse flag + the tab actions the menu uses */
const rightSidebarStore = useRightSidebarStore();

const {
  chatFloat,
  titlebarInset,
  middleColumnRef,
  composerDockHeight,
  middleColumnStyle,
  collapsedView,
  draggingFloat,
  resizingFloat,
  canFloatChat,
  sideExtra,
  viewportSize,
  startFloatDrag,
  moveFloatDrag,
  endFloatDrag,
  cancelFloatDrag,
  startFloatResize,
  moveFloatResize,
  endFloatResize,
  cancelFloatResize,
  collapseChatFloat,
  expandChatFloat,
  dockChatFloat,
  toggleChatFloat
} = useChatFloatShell(openSessionId);

// The This-session tab group belongs to the route's session: switching sessions
// shows that session's own tabs (or an empty group), never the previous one's.
watch(openSessionId, sid => rightSidebarStore.setActiveSession(sid), { immediate: true });
watch(openSessionId, sid => {
  if (sid && viewportSize.value.width < 760) uiStore.sidebarCollapsed = true;
});

/**
 * Close one right-sidebar tab. Closing a side-chat panel only detaches its
 * socket: the child session, checkpoint and caches survive until the parent
 * session is deleted.
 * @param tab The tab being closed.
 */
const handleCloseRightTab = (tab: RightSidebarTab): void => {
  if (tab.kind === 'sideChat' && tab.payload?.sessionId) {
    detachSideChatSession(tab.payload.sessionId);
  }
  // Keep it in the strip's recent-tabs menu (per-session or global).
  rightSidebarStore.rememberClosed(tab, openSessionId.value);
  rightSidebarStore.closeTab(tab.id);
  if (!rightSidebarStore.activeTabId && !chatFloat.floating) rightSidebarStore.collapse();
};
/** Mandatory new-session preset dialog state (shared with every New Chat entry point). */
const newSession = useNewSessionStore();

/**
 * The palette's static half: the menu grid, the toolbox, the notification list
 * and "New chat".
 *
 * Re-registered when the LOCALE changes (not on every render): the labels are
 * resolved i18n text, so an open palette must not keep answering in the old
 * language. Watching `locale` rather than a `watchEffect` is deliberate —
 * `registerStaticBatch` reads and writes the same registry refs, so a tracked
 * effect here would retrigger itself. Re-registration replaces by id.
 */
watch(
  locale,
  () =>
    registerStaticBatch([
      ...buildToolbarCommandEntries(toolbarContext, t),
      ...buildNotificationCommandEntries(toolbarContext, t),
      ...buildSessionCommandEntries(() => newSession.openDialog(), t)
    ]),
  { immediate: true }
);

/** Whether the Ctrl+K palette is open (transient UI state, never persisted). */
const commandPaletteOpen = ref(false);
const sessionActions = computed(() => {
  const sessionId = openSessionId.value;
  if (!sessionId) return [];
  return (
    [
      'taskFlowBoard',
      'sessionActivity',
      'contextViewer',
      'tokenBudget',
      'trajectory',
      'highRiskGuard',
      'sessionPreset'
    ] as const
  ).map(kind => ({
    id: 'panel.' + kind,
    label: t(
      kind === 'highRiskGuard'
        ? 'toolbar.highRiskGuard'
        : kind === 'trajectory'
          ? 'chatBox.openTrajectory'
          : 'rightSidebar.' + kind
    ),
    section: 'tools' as const,
    icon: 'pi pi-table',
    keywords: [kind],
    handler: () => {
      if (sessionId !== openSessionId.value) return;
      if (kind === 'tokenBudget' || kind === 'highRiskGuard') rightSidebarStore.openTab(kind, { sessionId });
      else rightSidebarStore.openTab(kind);
    }
  }));
});
const colorMode = useColorMode();
const paletteKeys = computed(() => {
  const keys = effectiveKeys('command-palette');
  return keys ? formatCombo(keys) : '';
});
const categories: Record<string, string> = {
  systemConfig: 'preferences',
  persona: 'preferences',
  account: 'preferences',
  webSearch: 'preferences',
  stats: 'activity',
  logs: 'activity',
  heartbeat: 'activity',
  cron: 'activity'
};
const sections = ['preferences', 'tools', 'activity'].map(name => ({
  name,
  tools: headerTools.filter(tool => (categories[tool.event] ?? 'tools') === name)
}));

// The shell owns the global commands the palette / shortcuts drive. The chords
// themselves come from the shortcut table (rebindable in Menu → System Settings), so
// these are plain actions registered by id.
const openCommandPalette = (): void => {
  commandPaletteOpen.value = true;
};
const { collapsed: isRightSidebarCollapsed } = storeToRefs(rightSidebarStore);

/**
 * Callback after system config is saved: the current session keeps its already-locked old
 * snapshot → the display stays unchanged;
 * we only re-read the current session's snapshot to confirm rendering (the latest global values
 * are picked up only when a new session opens).
 * `ensureSessionCharacter` is exported by SessionSidebar.vue for reuse.
 */
const loadCharacter = async () => {
  if (currentSessionId.value) {
    await ensureSessionCharacter(currentSessionId.value);
  }
};

/** Current session id (used for sidebar highlighting + the NuxtPage KeepAlive key) */
const currentSessionId = ref<string>();

/**
 * Tool trigger (header bar only; toolbar/images etc. have moved into [sid].vue along with the session main area)
 * @param type
 * @param event
 */
const handleOperate = (type: string, event: string) => {
  if (!event || type !== 'headerBar') return;
  toolbarCommands[event]?.();
};

/**
 * Settings menu (nine-grid) item click handler: first triggers the corresponding tool event,
 * then collapses the menu. Events reach dialogs and right-sidebar tabs through the same
 * handleOperate dispatch.
 * @param event
 */
/** Toolbox dialog visibility (transient, like the settings menu's flag). */
const isToolboxOpen = ref(false);

/**
 * Run one toolbox entry: close the dialog and dispatch through the same toolbar
 * registry the settings grid uses (so an entry cannot exist without a command).
 * @param event
 */
const handleToolboxSelect = (event: string) => {
  isToolboxOpen.value = false;
  handleOperate('headerBar', event);
};

const handleMenuSelect = (event: string) => {
  isSettingsMenuOpen.value = false;
  handleOperate('headerBar', event);
};

/**
 * Run one Current-session menu entry: close the dialog and open its right-sidebar
 * tab with this session's identity. These entries are session-scoped, so they do
 * not go through the global `toolbarCommands` registry.
 * @param event Session menu entry.
 */
const handleSessionMenuSelect = (event: string) => {
  isSettingsMenuOpen.value = false;
  const sessionId = currentSessionId.value;
  if (!sessionId) return;
  if (event === 'highRiskGuard') rightSidebarStore.openTab('highRiskGuard', { sessionId });
};

/** Collapse/expand the left history sidebar */
watch(isRightSidebarCollapsed, closed => {
  if (closed)
    nextTick(() =>
      middleColumnRef.value?.querySelector<HTMLElement>('[data-test=workbench-menu]')?.focus({ preventScroll: true })
    );
});
watch(isSidebarCollapsed, closed => {
  if (viewportSize.value.width >= 760 || chatFloat.floating) return;
  nextTick(() =>
    document
      .querySelector<HTMLElement>(closed ? '[data-test=toolbar-left] button' : '.wb-nav-back')
      ?.focus({ preventScroll: true })
  );
});
const toggleRightSidebar = () => {
  rightSidebarStore.toggle();
};

const toggleSidebar = () => {
  // While the chat floats the left column is widened by the float's split; the
  // same button now means "hide the sidebar" — close the window and collapse.
  if (chatFloat.floating) {
    dockChatFloat();
    uiStore.sidebarCollapsed = true;
    return;
  }
  isSidebarCollapsed.value = !isSidebarCollapsed.value;
};

// Load the global chat area background image after mount (session list fetching is already
// done inside the SessionSidebar component)

/**
 * Whether the first-run tour is on screen. Checked ONCE per boot against the
 * persisted `onboarding_completed` flag; the tour itself writes the flag on
 * finish AND on skip, so re-entering the UI never re-opens it.
 */
const onboardingVisible = ref(false);

onMounted(() => {
  chatBackgroundStore.loadBackground();
  // Global chords: the palette (Ctrl+K), a new session (Ctrl+N) and the left
  // sidebar (Ctrl+B). Registered by id; the shortcut table decides the keys and
  // a rebind takes effect on the next press.
  registerGlobalHandler('command-palette', openCommandPalette);
  registerGlobalHandler('new-session', () => newSession.openDialog());
  registerGlobalHandler('toggle-sidebar', toggleSidebar);
  // The notification badge must keep counting while its tab is closed, so the
  // listener lives in the store (registered once) and the session socket is
  // established here — the notification TAB is lazily mounted and would
  // otherwise be the first to open it.
  notifications.subscribe();
  // First-run check AFTER the shell is usable: the dialog only needs the flag,
  // and a slow read must not delay the socket subscription above.
  void getAppFlag<boolean>('onboarding_completed').then(done => {
    if (!done) onboardingVisible.value = true;
  });
  // Same for the web-search downgrade frame: it arrives while a TURN runs, so
  // the listener cannot live in the session page (the user may be looking at
  // another session) nor in the Web Search tab (lazily mounted).
  webSearchStore.subscribe();
  useWs();
});

onBeforeUnmount(() => {
  unregisterGlobalHandler('command-palette', openCommandPalette);
  unregisterGlobalHandler('new-session');
  unregisterGlobalHandler('toggle-sidebar');
});
</script>
