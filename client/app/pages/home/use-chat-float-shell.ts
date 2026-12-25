/**
 * Floating conversation column shell: collapse/expand, dock/restore, the
 * right-sidebar maximize handshake and the window resize listener.
 *
 * Extracted from `pages/home/index.vue` (F1). Geometry and pointer gestures
 * live in `use-chat-float-geometry.ts`; the page only destructures the
 * returned bindings its template consumes.
 */
import type { Ref } from 'vue';
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import {
  clampCollapsedPosition,
  clampFloatingPosition,
  distributeSideExtra,
  isFloatingAvailable
} from '@/common/floating-window';
import { useChatFloatStore } from '~/stores/chat-float';
import { useSidebarWidthStore } from '~/stores/sidebar-width';
import { useChatFloatGeometry } from './use-chat-float-geometry';

/** @param openSessionId The route's active session id (drives dock rebind). */
export function useChatFloatShell(openSessionId: Ref<string>) {
  const uiStore = useUiStore();
  const rightSidebarStore = useRightSidebarStore();
  const sidebarWidthStore = useSidebarWidthStore();
  const chatFloat = useChatFloatStore();
  const {
    titlebarInset,
    viewportSize,
    floatSlot,
    middleColumnRef,
    composerDockHeight,
    collapsedHeight,
    collapsedView,
    baseFloatSize,
    floatSize,
    canFloatChat,
    resizePosition,
    floatPosition,
    middleColumnStyle,
    draggingFloat,
    resizingFloat,
    bindComposerDock,
    unbindComposerDock,
    clearInteractions,
    startFloatDrag,
    moveFloatDrag,
    endFloatDrag,
    cancelFloatDrag,
    startFloatResize,
    moveFloatResize,
    endFloatResize,
    cancelFloatResize
  } = useChatFloatGeometry(chatFloat);

  /** Collapse the normal window into the input-only bar (one click). */
  const collapseChatFloat = (): void => {
    if (!chatFloat.floating || collapsedView.value || composerDockHeight.value <= 0) return;
    // Same geometry as a drag-collapse: keep the composer's bottom in place.
    const width = floatSize.value.width;
    const bottom = floatPosition.value.top + floatSize.value.height;
    chatFloat.setCollapsed(true);
    resizePosition.value = clampCollapsedPosition(
      { left: floatPosition.value.left, top: bottom - collapsedHeight.value },
      floatSlot.value,
      { width, height: collapsedHeight.value }
    );
  };

  /** Leave the input-only bar, restoring the stored/default height. */
  const expandChatFloat = (): void => {
    // Grow upward: the bar's bottom (the composer) stays put.
    const bottom = floatPosition.value.top + collapsedHeight.value;
    const nextSize = baseFloatSize.value;
    chatFloat.setCollapsed(false);
    resizePosition.value = clampFloatingPosition(
      { left: floatPosition.value.left, top: bottom - nextSize.height },
      floatSlot.value,
      nextSize
    );
  };

  /**
   * Extra width each side column receives while the chat floats: the docked
   * middle column's width, split equally between the sides that are expanded
   * (only one expanded → it takes everything; none → nothing grows). A maximized
   * right panel covers the shell, so it counts as unexpanded for the split.
   */
  const sideExtra = computed(() => {
    if (!chatFloat.floating) return { left: 0, right: 0 };
    const left = uiStore.sidebarCollapsed ? 0 : sidebarWidthStore.width;
    const right = rightSidebarStore.collapsed || rightSidebarStore.maximized ? 0 : rightSidebarStore.width;
    return distributeSideExtra(left, right, viewportSize.value.width);
  });
  // Narrow-window safety net (ZCode's shell behaviour): when the conversation is
  // squeezed below a readable width, the accessory columns retract — right first,
  // left second. Only WINDOW resizes trigger it, so opening a panel by hand is
  // never undone by the layout. Suspended while the chat floats: the middle
  // column takes no flex width then, so measuring would retract the widened sides.
  const { measure: measureAutoCollapse } = useAutoCollapse({
    // Read/write the store state directly: `storeToRefs` drops primitive keys on a
    // plain reactive store (and the test double is exactly that), which would
    // leave this accessor reading `undefined`.
    isSidebarCollapsed: () => uiStore.sidebarCollapsed,
    setSidebarCollapsed: value => {
      uiStore.sidebarCollapsed = value;
    },
    sidebarWidth: () => sidebarWidthStore.width,
    isRightCollapsed: () => rightSidebarStore.collapsed,
    setRightCollapsed: value => {
      rightSidebarStore.collapsed = value;
    },
    rightSidebarWidth: () => rightSidebarStore.width,
    isSuspended: () => chatFloat.floating
  });

  /**
   * What the shell looked like when the right panel maximized (see the watcher
   * below). Declared here because dockChatFloat consumes it to suppress the
   * watcher's own restore branch.
   */
  const preMaximizeSnapshot = ref<{ leftExpanded: boolean; middleFloating: boolean } | null>(null);

  /**
   * Put the conversation column back into the flow. The drag leftovers are
   * cleared and the auto-collapse net re-measures once the restored layout is on
   * screen (its resize path was paused while the window floated).
   */
  function dockChatFloat(): void {
    // A maximized right panel is what pushed the conversation out into the float;
    // docking must restore it, or the docked column stays hidden under the
    // full-screen overlay. Clear the snapshot FIRST: the maximize watcher's
    // restore branch would otherwise call dockChatFloat again (double dock).
    if (rightSidebarStore.maximized) {
      preMaximizeSnapshot.value = null;
      rightSidebarStore.maximized = false;
    }
    chatFloat.dock();
    // Docking resets the input-only state: the next open is the normal window.
    chatFloat.setCollapsed(false);
    clearInteractions();
    unbindComposerDock();
    void nextTick(() => {
      requestAnimationFrame(() => measureAutoCollapse());
    });
  }

  /** Flip between the docked column and the floating window. */
  function toggleChatFloat(): void {
    if (chatFloat.floating) {
      dockChatFloat();
      return;
    }
    if (!canFloatChat.value) return;
    chatFloat.open();
  }

  // The input-only bar needs the composer dock's measured height: bind when the
  // window opens, on a session switch, and on a reload that persisted an open
  // float (the immediate call runs before mount, so the bind is deferred a frame).
  watch(
    () => chatFloat.floating,
    floating => {
      if (!floating) {
        unbindComposerDock();
        return;
      }
      // The page is already mounted when a click opens the float; the rAF retry
      // covers the persisted-open boot and a just-switched session page.
      void nextTick(() => {
        bindComposerDock();
        requestAnimationFrame(bindComposerDock);
      });
    },
    { immediate: true }
  );
  watch(openSessionId, () => {
    if (!chatFloat.floating) return;
    void nextTick(() => requestAnimationFrame(bindComposerDock));
  });
  /**
   * The right sidebar's global expand covers the shell, so the conversation has
   * to leave the layout while it is open. Snapshot the states that were true at
   * the moment it expanded (BEFORE auto-floating, or "was docked" would be
   * recorded as "was floating"):
   *  - on expand: remember (left expanded?, chat floating?) and always float;
   *  - on restore: keep floating only when the left was expanded AND the chat was
   *    already floating; every other combination docks.
   * `immediate` covers a boot with a persisted `maximized`: the boot state is the
   * snapshot. (The ref itself is declared above dockChatFloat, which consumes it.)
   */
  watch(
    () => rightSidebarStore.maximized,
    maximized => {
      if (maximized) {
        preMaximizeSnapshot.value = {
          leftExpanded: !uiStore.sidebarCollapsed,
          middleFloating: chatFloat.floating
        };
        // A maximize implies an expanded panel. The explicit toggle does this too;
        // the boot path (a persisted `maximized`) does not, and a persisted
        // collapsed flag would leave the overlay with no body — and therefore no
        // restore button — on screen.
        rightSidebarStore.expand?.();
        if (!chatFloat.floating && canFloatChat.value) chatFloat.open();
        return;
      }
      const snapshot = preMaximizeSnapshot.value;
      // `immediate` also runs the restore branch on a normal boot (maximized is
      // false). Only a maximize that actually happened may change the float then —
      // otherwise a persisted floating window would be docked on every reload.
      if (!snapshot) return;
      preMaximizeSnapshot.value = null;
      const keepFloating = !!snapshot.leftExpanded && !!snapshot.middleFloating && canFloatChat.value;
      if (keepFloating) chatFloat.open();
      else dockChatFloat();
    },
    { immediate: true }
  );

  /** Keep the float's geometry valid when the window changes size. */
  const onViewportResize = (): void => {
    viewportSize.value = { width: window.innerWidth, height: window.innerHeight };
    if (chatFloat.floating && !isFloatingAvailable(window.innerWidth)) {
      dockChatFloat();
      return;
    }
    // A resized window keeps its corner; the computed size already re-clamps.
    // The input-only bar also re-applies the pill's clearance (a shorter window
    // can otherwise push its top under the title bar).
    if (resizePosition.value) {
      resizePosition.value = collapsedView.value
        ? clampCollapsedPosition(resizePosition.value, floatSlot.value, floatSize.value)
        : clampFloatingPosition(resizePosition.value, floatSlot.value, floatSize.value);
    }
  };

  onMounted(() => {
    // The float's geometry follows the window: its size and anchor are re-derived
    // on resize, and a window too narrow no longer offers the float.
    viewportSize.value = { width: window.innerWidth, height: window.innerHeight };
    window.addEventListener('resize', onViewportResize);
  });

  onBeforeUnmount(() => {
    window.removeEventListener('resize', onViewportResize);
    unbindComposerDock();
    clearInteractions();
  });

  return {
    chatFloat,
    titlebarInset,
    middleColumnRef,
    composerDockHeight,
    middleColumnStyle,
    draggingFloat,
    resizingFloat,
    startFloatDrag,
    moveFloatDrag,
    endFloatDrag,
    cancelFloatDrag,
    startFloatResize,
    moveFloatResize,
    endFloatResize,
    cancelFloatResize,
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
  };
}
