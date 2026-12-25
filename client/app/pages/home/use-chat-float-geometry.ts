/**
 * Floating conversation column geometry and pointer gestures: viewport slot,
 * drag/resize handles, composer-dock measurement and the input-only bar height.
 *
 * Extracted from `pages/home/index.vue` (F1) to keep the shell orchestration
 * composable under the size gate. Stateful gestures stay here; the store and
 * lifecycle wiring live in `use-chat-float-shell.ts`.
 */
import { computed, ref, shallowRef } from 'vue';
import {
  FLOATING_DRAG_CLICK_THRESHOLD_PX,
  FLOATING_MARGIN_PX,
  FLOATING_RESIZE_HEIGHT_MAX_PX,
  FLOATING_RESIZE_HEIGHT_MIN_PX,
  FLOATING_RESIZE_WIDTH_MAX_PX,
  FLOATING_RESIZE_WIDTH_MIN_PX,
  clampCollapsedHeight,
  clampCollapsedPosition,
  clampFloatingPosition,
  floatingSlotForViewport,
  isFloatingAvailable,
  resolveFloatingPosition,
  resolveFloatingSize,
  resolveNearestFloatingAnchor,
  type FloatingPosition,
  type FloatingSize
} from '@/common/floating-window';
import { middleMinWidthCss } from '@/common/layout';
import { TITLEBAR_HEIGHT } from '@/common/titlebar';
import type { useChatFloatStore } from '~/stores/chat-float';
import { isTauriRuntime } from '~/utils/project-directory';

/** @param chatFloat The persisted floating-window store (injected to keep this module store-free). */
export function useChatFloatGeometry(chatFloat: ReturnType<typeof useChatFloatStore>) {
  const isDesktop = isTauriRuntime();
  const titlebarInset = isDesktop ? TITLEBAR_HEIGHT : 0;
  /** Viewport size the float geometry is derived from (updated on window resize). */
  const viewportSize = ref({
    width: typeof window === 'undefined' ? 0 : window.innerWidth,
    height: typeof window === 'undefined' ? 0 : window.innerHeight
  });
  /**
   * The shell's usable content area: the float stays inside it AND below the
   * title bar. Passing the titlebar-adjusted slot means every clamp, snap anchor
   * and size cap keeps its clearance without any extra math at the call sites.
   */
  const floatSlot = computed(() =>
    floatingSlotForViewport(viewportSize.value.width, viewportSize.value.height, titlebarInset)
  );
  /** The middle column element (the composer dock is measured inside it). */
  const middleColumnRef = ref<HTMLElement | null>(null);
  /** Measured height of the composer dock (0 = no session page / not measured yet). */
  const composerDockHeight = ref(0);
  let composerDockObserver: ResizeObserver | null = null;
  let observedDock: HTMLElement | null = null;

  /** The resting size: the user's saved size, or the viewport-ratio default. */
  const baseFloatSize = computed(() =>
    resolveFloatingSize(floatSlot.value, { width: chatFloat.width, height: chatFloat.height })
  );
  /** The input-only bar's height: the composer dock (a fallback while unmeasured). */
  const collapsedHeight = computed(() =>
    clampCollapsedHeight(composerDockHeight.value > 0 ? composerDockHeight.value : 160, floatSlot.value)
  );
  /** True while a downward resize has crossed the expanded minimum. */
  const resizingCollapsed = ref(false);
  /** The input-only presentation: persisted, or previewed live during a resize. */
  const collapsedView = computed(() => chatFloat.floating && (chatFloat.collapsed || resizingCollapsed.value));
  /** Live resize preview (null = no resize in progress). */
  const resizeDraft = shallowRef<FloatingSize | null>(null);
  /** The window's size: the input-only bar, a live resize, or the resting size. */
  const floatSize = computed<FloatingSize>(() => {
    const width = resizeDraft.value?.width ?? baseFloatSize.value.width;
    if (collapsedView.value) return { width, height: collapsedHeight.value };
    return resizeDraft.value ?? baseFloatSize.value;
  });
  /** Whether this window is wide enough to offer the float at all. */
  const canFloatChat = computed(() => isFloatingAvailable(viewportSize.value.width));
  /** Live drag position (null = resting on the anchor). */
  const dragPosition = shallowRef<FloatingPosition | null>(null);
  /** Top-left corner kept after a resize (the anchor re-applies on the next move). */
  const resizePosition = shallowRef<FloatingPosition | null>(null);
  /** The window's current corner: dragging > resizing > the anchor. */
  const floatPosition = computed<FloatingPosition>(() => {
    const explicit = dragPosition.value ?? resizePosition.value;
    if (explicit) return explicit;
    const resting = resolveFloatingPosition(chatFloat.anchor, floatSlot.value, floatSize.value);
    // The input-only bar's expand pill hangs above the bar: keep the bar far
    // enough below the title bar for the pill to stay visible.
    return collapsedView.value ? clampCollapsedPosition(resting, floatSlot.value, floatSize.value) : resting;
  });

  /** (Re)bind the composer-dock observer to the active session page's dock. */
  const bindComposerDock = (): void => {
    const dock = middleColumnRef.value?.querySelector<HTMLElement>('[data-test="chat-composer-dock"]') ?? null;
    composerDockHeight.value = dock ? Math.round(dock.getBoundingClientRect().height) : 0;
    if (dock === observedDock) return;
    composerDockObserver?.disconnect();
    composerDockObserver = null;
    observedDock = dock;
    if (!dock || typeof ResizeObserver === 'undefined') return;
    composerDockObserver = new ResizeObserver(() => {
      composerDockHeight.value = Math.round(dock.getBoundingClientRect().height);
    });
    composerDockObserver.observe(dock);
  };

  /** Stop measuring the dock (the float is docked, or the page is gone). */
  const unbindComposerDock = (): void => {
    composerDockObserver?.disconnect();
    composerDockObserver = null;
    observedDock = null;
    composerDockHeight.value = 0;
  };
  /**
   * The middle column's box. Docked it keeps the conversation's double floor;
   * floating it takes the window's geometry and drops the floor (`minWidth: 0`),
   * or a 35%-viewport minimum would win over the computed width.
   */
  const middleColumnStyle = computed(() =>
    chatFloat.floating
      ? {
          left: `${floatPosition.value.left}px`,
          top: `${floatPosition.value.top}px`,
          width: `${floatSize.value.width}px`,
          height: `${floatSize.value.height}px`,
          minWidth: '0px'
        }
      : { minWidth: middleMinWidthCss() }
  );
  /** True while the header is being dragged (disables the snap transition). */
  const draggingFloat = ref(false);
  let floatDrag: {
    pointerId: number;
    startX: number;
    startY: number;
    origin: FloatingPosition;
    moved: boolean;
  } | null = null;
  let pendingDrag: FloatingPosition | null = null;
  let dragFrame = 0;

  /** Flush the coalesced drag position (one style patch per animation frame). */
  const applyPendingDrag = (): void => {
    dragFrame = 0;
    if (!pendingDrag) return;
    dragPosition.value = clampFloatingPosition(pendingDrag, floatSlot.value, floatSize.value);
  };

  const startFloatDrag = (event: PointerEvent): void => {
    if (event.button !== 0) return;
    // A control inside the header (the restore button) must keep its own click.
    if ((event.target as HTMLElement | null)?.closest('button, a, input, [contenteditable="true"]')) return;
    const header = event.currentTarget as HTMLElement;
    try {
      header.setPointerCapture?.(event.pointerId);
    } catch {
      // Pointer capture is an enhancement (and absent in a bare test DOM).
    }
    floatDrag = {
      pointerId: event.pointerId,
      startX: event.clientX,
      startY: event.clientY,
      origin: floatPosition.value,
      moved: false
    };
    event.preventDefault();
  };

  const moveFloatDrag = (event: PointerEvent): void => {
    const session = floatDrag;
    if (!session || session.pointerId !== event.pointerId) return;
    const dx = event.clientX - session.startX;
    const dy = event.clientY - session.startY;
    if (!session.moved && Math.hypot(dx, dy) < FLOATING_DRAG_CLICK_THRESHOLD_PX) return;
    session.moved = true;
    draggingFloat.value = true;
    pendingDrag = { left: session.origin.left + dx, top: session.origin.top + dy };
    if (!dragFrame) dragFrame = requestAnimationFrame(applyPendingDrag);
  };

  /**
   * End a drag: a sub-threshold pointer sequence is a click; a real drag snaps to
   * the nearest anchor (or, when cancelled, returns to the anchor it started
   * from — the drag position is simply dropped).
   * @param event The pointerup / pointercancel event.
   * @param snap Whether to snap to the nearest anchor (false = abandon the drag).
   */
  const finishFloatDrag = (event: PointerEvent, snap: boolean): void => {
    const session = floatDrag;
    if (!session || session.pointerId !== event.pointerId) return;
    floatDrag = null;
    try {
      (event.currentTarget as HTMLElement).releasePointerCapture?.(event.pointerId);
    } catch {
      // The pointer is already gone; nothing to release.
    }
    if (!session.moved) {
      draggingFloat.value = false;
      pendingDrag = null;
      return;
    }
    if (dragFrame) {
      cancelAnimationFrame(dragFrame);
      dragFrame = 0;
    }
    if (pendingDrag) dragPosition.value = clampFloatingPosition(pendingDrag, floatSlot.value, floatSize.value);
    pendingDrag = null;
    draggingFloat.value = false;
    const dropped = dragPosition.value ?? floatPosition.value;
    dragPosition.value = null;
    if (snap) {
      chatFloat.setAnchor(resolveNearestFloatingAnchor(dropped, floatSlot.value, floatSize.value));
      // The anchor now owns the position; a resize offset from before must not win.
      resizePosition.value = null;
    }
  };

  const endFloatDrag = (event: PointerEvent): void => finishFloatDrag(event, true);
  const cancelFloatDrag = (event: PointerEvent): void => finishFloatDrag(event, false);

  type FloatResizeMode = 'left' | 'right' | 'bottom';

  /** True while an edge is being dragged (disables the snap transition). */
  const resizingFloat = ref(false);
  let floatResize: {
    pointerId: number;
    mode: FloatResizeMode;
    startX: number;
    startY: number;
    startWidth: number;
    startHeight: number;
    startLeft: number;
    startTop: number;
    moved: boolean;
  } | null = null;

  /**
   * Start dragging one edge. The opposite edge (and the top) stay put; the
   * position override is captured so a width drag never re-centers the window.
   * @param event The pointerdown event.
   * @param mode Which edge is being dragged.
   */
  const startFloatResize = (event: PointerEvent, mode: FloatResizeMode): void => {
    if (event.button !== 0) return;
    event.preventDefault();
    event.stopPropagation();
    const edge = event.currentTarget as HTMLElement;
    try {
      edge.setPointerCapture?.(event.pointerId);
    } catch {
      // Pointer capture is an enhancement (and absent in a bare test DOM).
    }
    resizePosition.value = floatPosition.value;
    floatResize = {
      pointerId: event.pointerId,
      mode,
      startX: event.clientX,
      startY: event.clientY,
      startWidth: floatSize.value.width,
      startHeight: collapsedView.value ? collapsedHeight.value : floatSize.value.height,
      startLeft: floatPosition.value.left,
      startTop: floatPosition.value.top,
      moved: false
    };
    resizingFloat.value = true;
  };

  const moveFloatResize = (event: PointerEvent): void => {
    const session = floatResize;
    if (!session || session.pointerId !== event.pointerId) return;
    const dx = event.clientX - session.startX;
    const dy = event.clientY - session.startY;
    if (!session.moved && Math.hypot(dx, dy) < FLOATING_DRAG_CLICK_THRESHOLD_PX) return;
    session.moved = true;
    const slot = floatSlot.value;
    if (session.mode === 'bottom') {
      const rawHeight = session.startHeight + dy;
      // Below the expanded minimum the window becomes the input-only bar. Keep
      // the composer (the bar's bottom) where it was, so the input box does not
      // jump when the message area disappears.
      if (composerDockHeight.value > 0 && rawHeight < FLOATING_RESIZE_HEIGHT_MIN_PX) {
        resizingCollapsed.value = true;
        resizePosition.value = clampCollapsedPosition(
          {
            left: session.startLeft,
            top: session.startTop + session.startHeight - collapsedHeight.value
          },
          slot,
          { width: session.startWidth, height: collapsedHeight.value }
        );
        resizeDraft.value = { width: session.startWidth, height: collapsedHeight.value };
        return;
      }
      resizingCollapsed.value = false;
      const maxHeight = Math.max(
        FLOATING_RESIZE_HEIGHT_MIN_PX,
        Math.min(FLOATING_RESIZE_HEIGHT_MAX_PX, slot.top + slot.height - session.startTop - FLOATING_MARGIN_PX)
      );
      resizeDraft.value = {
        width: session.startWidth,
        height: Math.min(maxHeight, Math.max(FLOATING_RESIZE_HEIGHT_MIN_PX, rawHeight))
      };
      return;
    }
    let width: number;
    if (session.mode === 'right') {
      const maxWidth = Math.max(
        FLOATING_RESIZE_WIDTH_MIN_PX,
        Math.min(FLOATING_RESIZE_WIDTH_MAX_PX, slot.width - session.startLeft - FLOATING_MARGIN_PX)
      );
      width = Math.min(maxWidth, Math.max(FLOATING_RESIZE_WIDTH_MIN_PX, session.startWidth + dx));
    } else {
      // Left edge: the right edge stays fixed.
      const rightEdge = session.startLeft + session.startWidth;
      const minLeft = Math.max(slot.left + FLOATING_MARGIN_PX, rightEdge - FLOATING_RESIZE_WIDTH_MAX_PX);
      const maxLeft = rightEdge - FLOATING_RESIZE_WIDTH_MIN_PX;
      const left = Math.min(maxLeft, Math.max(minLeft, session.startLeft + dx));
      width = rightEdge - left;
      resizePosition.value = { left, top: session.startTop };
    }
    resizeDraft.value = {
      width,
      height: collapsedView.value ? collapsedHeight.value : session.startHeight
    };
  };

  /**
   * Finish a resize: commit the size (or the input-only state) on release, drop
   * the preview on cancel.
   * @param event The pointerup / pointercancel event.
   * @param commit Whether to persist the draft.
   */
  const finishFloatResize = (event: PointerEvent, commit: boolean): void => {
    const session = floatResize;
    if (!session || session.pointerId !== event.pointerId) return;
    floatResize = null;
    try {
      (event.currentTarget as HTMLElement).releasePointerCapture?.(event.pointerId);
    } catch {
      // The pointer is already gone; nothing to release.
    }
    if (!session.moved) {
      resizeDraft.value = null;
      resizingCollapsed.value = false;
      resizingFloat.value = false;
      return;
    }
    const draft = resizeDraft.value;
    if (commit && draft) {
      if (session.mode === 'bottom') {
        if (resizingCollapsed.value) {
          // Keep the last expanded height so the expand control restores it.
          chatFloat.setCollapsed(true);
        } else {
          chatFloat.setCollapsed(false);
          chatFloat.setSize({ width: chatFloat.width, height: draft.height });
        }
      } else {
        chatFloat.setSize({ width: draft.width, height: chatFloat.height });
      }
    }
    resizeDraft.value = null;
    resizingCollapsed.value = false;
    resizingFloat.value = false;
  };

  const endFloatResize = (event: PointerEvent): void => finishFloatResize(event, true);
  const cancelFloatResize = (event: PointerEvent): void => finishFloatResize(event, false);

  /** Drop every transient drag/resize handle (called when docking or unmounting). */
  const clearInteractions = (): void => {
    dragPosition.value = null;
    resizePosition.value = null;
    resizeDraft.value = null;
    resizingCollapsed.value = false;
    resizingFloat.value = false;
    pendingDrag = null;
    draggingFloat.value = false;
    floatDrag = null;
    floatResize = null;
    if (dragFrame) {
      cancelAnimationFrame(dragFrame);
      dragFrame = 0;
    }
  };

  return {
    titlebarInset,
    viewportSize,
    floatSlot,
    middleColumnRef,
    composerDockHeight,
    collapsedHeight,
    resizingCollapsed,
    collapsedView,
    resizeDraft,
    baseFloatSize,
    floatSize,
    canFloatChat,
    dragPosition,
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
  };
}
