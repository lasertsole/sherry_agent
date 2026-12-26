/**
 * Free-size viewport, zoom, fit-scale and eight-handle resize drag state
 * machine for the browser panel (extracted from `BrowserPanel.vue` as part of
 * F4). Reads/writes the per-instance browser state through `useToolboxStore`
 * and sends CDP `viewport` frames (80 ms trailing) when free size changes.
 */
import { computed, ref, watch, type ComputedRef } from 'vue';
import type { BrowserChannel } from '~/composables/browser-channel';
import type { BrowserZoom } from '~/stores/toolbox';
import { browserZoomScale, useToolboxStore } from '~/stores/toolbox';

/** Collaborators supplied by the owning panel (getters keep reactive state live). */
export interface BrowserViewportDeps {
  stateKey: () => string;
  cdp: ComputedRef<boolean>;
  responsive: ComputedRef<boolean>;
  viewport: ComputedRef<{ width: number; height: number }>;
  getChannel: () => BrowserChannel | null;
}

/** The eight resize handles: four edges and four corners (ZCode's own set). */
export const RESIZE_HANDLES: ReadonlyArray<{
  key: string;
  className: string;
  style?: Record<string, string>;
  grip: string;
  widthDirection: -1 | 0 | 1;
  heightDirection: -1 | 0 | 1;
}> = [
  {
    key: 'left',
    className: 'top-0 cursor-ew-resize',
    style: { left: '-6px', width: '6px', height: '100%' },
    grip: 'pi pi-bars rotate-90',
    widthDirection: -1,
    heightDirection: 0
  },
  {
    key: 'right',
    className: 'top-0 cursor-ew-resize',
    style: { right: '-6px', width: '6px', height: '100%' },
    grip: 'pi pi-bars rotate-90',
    widthDirection: 1,
    heightDirection: 0
  },
  {
    key: 'top',
    className: 'left-0 cursor-ns-resize',
    style: { top: '-6px', height: '6px', width: '100%' },
    grip: 'pi pi-bars',
    widthDirection: 0,
    heightDirection: -1
  },
  {
    key: 'bottom',
    className: 'left-0 cursor-ns-resize',
    style: { bottom: '-6px', height: '6px', width: '100%' },
    grip: 'pi pi-bars',
    widthDirection: 0,
    heightDirection: 1
  },
  {
    key: 'top-left',
    className: 'cursor-nwse-resize',
    style: { top: '-6px', left: '-6px', width: '12px', height: '12px' },
    grip: '',
    widthDirection: -1,
    heightDirection: -1
  },
  {
    key: 'top-right',
    className: 'cursor-nesw-resize',
    style: { top: '-6px', right: '-6px', width: '12px', height: '12px' },
    grip: '',
    widthDirection: 1,
    heightDirection: -1
  },
  {
    key: 'bottom-left',
    className: 'cursor-nesw-resize',
    style: { bottom: '-6px', left: '-6px', width: '12px', height: '12px' },
    grip: '',
    widthDirection: -1,
    heightDirection: 1
  },
  {
    key: 'bottom-right',
    className: 'cursor-nwse-resize',
    style: { bottom: '-6px', right: '-6px', width: '12px', height: '12px' },
    grip: '',
    widthDirection: 1,
    heightDirection: 1
  }
];

export type ResizeHandle = (typeof RESIZE_HANDLES)[number];

/**
 * Create the viewport / zoom / resize state machine.
 * @param deps
 */
export function useBrowserViewport(deps: BrowserViewportDeps) {
  const { stateKey, cdp, responsive, viewport, getChannel } = deps;
  const store = useToolboxStore();

  /** The canvas under the frame (the free-size mode's scroll viewport). */
  const canvasRef = ref<HTMLElement | null>(null);
  /** The zoom picker's value (per instance). */
  const zoom = computed(() => store.browserFor(stateKey()).zoom);

  /** Free-size changes drive real device emulation in CDP mode (80 ms trailing). */
  let viewportTimer: ReturnType<typeof setTimeout> | null = null;
  function scheduleViewport(): void {
    if (viewportTimer) clearTimeout(viewportTimer);
    viewportTimer = setTimeout(() => {
      viewportTimer = null;
      if (!cdp.value || !getChannel()) return;
      if (responsive.value) {
        getChannel()!.send({
          event: 'viewport',
          width: viewport.value.width,
          height: viewport.value.height,
          scale: 1,
          mobile: viewport.value.width < 700
        });
      } else {
        // Leaving free size restores a desktop frame.
        getChannel()!.send({ event: 'viewport', width: 1280, height: 900, scale: 1, mobile: false });
      }
    }, 80);
  }

  /** The scale the frame is drawn at: an explicit zoom or, for `fit`, down to the panel. */
  const frameScale = computed(() => {
    const explicit = browserZoomScale(zoom.value);
    if (explicit !== null) return explicit;
    const canvas = canvasRef.value;
    if (!canvas || !canvas.clientWidth || !canvas.clientHeight) return 1;
    return Math.min(
      1,
      (canvas.clientWidth - 32) / viewport.value.width,
      (canvas.clientHeight - 32) / viewport.value.height
    );
  });

  /** In-flight drag (pointer capture; deltas divide by the render scale). */
  const drag = ref<{
    pointerId: number;
    startX: number;
    startY: number;
    start: { width: number; height: number };
    widthDirection: -1 | 0 | 1;
    heightDirection: -1 | 0 | 1;
  } | null>(null);

  watch([viewport, zoom, responsive], scheduleViewport, { deep: true });

  /** Width / height input drafts: the store only sees confirmed `change` values. */
  const draftWidth = ref(viewport.value.width);
  const draftHeight = ref(viewport.value.height);
  watch(
    viewport,
    next => {
      draftWidth.value = next.width;
      draftHeight.value = next.height;
    },
    { deep: true }
  );

  /** Commit the typed size (clamped by the store) and echo the clamped value back. */
  const applySize = (): void => {
    store.setBrowserViewport(stateKey(), {
      width: Number(draftWidth.value) || viewport.value.width,
      height: Number(draftHeight.value) || viewport.value.height
    });
    draftWidth.value = store.browserFor(stateKey()).viewport.width;
    draftHeight.value = store.browserFor(stateKey()).viewport.height;
  };

  const onZoomChange = (event: Event): void => {
    store.setBrowserZoom(stateKey(), (event.target as HTMLSelectElement).value as BrowserZoom);
  };

  const toggleResponsive = (): void => {
    store.setBrowserResponsive(stateKey(), !responsive.value);
  };

  /**
   * Begin a resize drag with pointer capture.
   * @param handle
   * @param event
   */
  const beginResize = (handle: ResizeHandle, event: PointerEvent): void => {
    if (event.pointerType === 'mouse' && event.button !== 0) return;
    event.preventDefault();
    event.stopPropagation();
    try {
      (event.currentTarget as HTMLElement).setPointerCapture(event.pointerId);
    } catch {
      // Capture is best-effort.
    }
    drag.value = {
      pointerId: event.pointerId,
      startX: event.clientX,
      startY: event.clientY,
      start: { ...viewport.value },
      widthDirection: handle.widthDirection,
      heightDirection: handle.heightDirection
    };
  };

  /**
   * Apply a drag delta (screen px / render scale so a scaled frame follows 1:1).
   * @param event
   */
  const onResizeMove = (event: PointerEvent): void => {
    const active = drag.value;
    if (!active || active.pointerId !== event.pointerId) return;
    if (event.pointerType === 'mouse' && (event.buttons & 1) === 0) {
      drag.value = null;
      return;
    }
    const scale = frameScale.value > 0 ? frameScale.value : 1;
    store.setBrowserViewport(stateKey(), {
      width: active.start.width + ((event.clientX - active.startX) / scale) * active.widthDirection,
      height: active.start.height + ((event.clientY - active.startY) / scale) * active.heightDirection
    });
  };

  const endResize = (event: PointerEvent): void => {
    if (drag.value && drag.value.pointerId === event.pointerId) drag.value = null;
  };

  /**
   * Resize from the keyboard (arrows; Shift moves 10px at a time).
   * @param handle
   * @param event
   */
  const onResizeKey = (handle: ResizeHandle, event: KeyboardEvent): void => {
    const step = event.shiftKey ? 10 : 1;
    const deltas: Record<string, [number, number]> = {
      ArrowLeft: [-1, 0],
      ArrowRight: [1, 0],
      ArrowUp: [0, -1],
      ArrowDown: [0, 1]
    };
    const delta = deltas[event.key];
    if (!delta) return;
    event.preventDefault();
    store.setBrowserViewport(stateKey(), {
      width: viewport.value.width + delta[0] * step * (handle.widthDirection || 0),
      height: viewport.value.height + delta[1] * step * (handle.heightDirection || 0)
    });
  };

  /** Clear the trailing viewport timer on unmount. */
  const dispose = (): void => {
    if (viewportTimer) clearTimeout(viewportTimer);
  };

  return {
    canvasRef,
    frameScale,
    drag,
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
    dispose
  };
}
