/**
 * CDP pointer / wheel / keyboard input forwarding for the browser panel
 * (extracted from `BrowserPanel.vue` as part of F4). Translates DOM events on
 * the screencast surface into CDP `input` frames on the panel's channel, using
 * the page's own CSS coordinate space (the emulated viewport width in free-size
 * mode, otherwise the frame's pixel width).
 */
import type { BrowserChannel } from '~/composables/browser-channel';

/** Collaborators supplied by the owning panel (getters keep live state current). */
export interface BrowserInputDeps {
  cdp: () => boolean;
  inputWidth: () => number;
  getChannel: () => BrowserChannel | null;
}

/**
 * CDP modifier bitmask (Alt=1, Ctrl=2, Meta=4, Shift=8 — CDP's own order).
 * @param event
 * @param event.altKey
 * @param event.ctrlKey
 * @param event.metaKey
 * @param event.shiftKey
 */
function modifierBits(event: { altKey: boolean; ctrlKey: boolean; metaKey: boolean; shiftKey: boolean }): number {
  return (event.altKey ? 1 : 0) | (event.ctrlKey ? 2 : 0) | (event.metaKey ? 4 : 0) | (event.shiftKey ? 8 : 0);
}

/** Named keys CDP wants a code + virtual key for. */
const SPECIAL_KEYS: Record<string, { code: string; vk: number }> = {
  Enter: { code: 'Enter', vk: 13 },
  Tab: { code: 'Tab', vk: 9 },
  Escape: { code: 'Escape', vk: 27 },
  Backspace: { code: 'Backspace', vk: 8 },
  Delete: { code: 'Delete', vk: 46 },
  ArrowUp: { code: 'ArrowUp', vk: 38 },
  ArrowDown: { code: 'ArrowDown', vk: 40 },
  ArrowLeft: { code: 'ArrowLeft', vk: 37 },
  ArrowRight: { code: 'ArrowRight', vk: 39 },
  PageUp: { code: 'PageUp', vk: 33 },
  PageDown: { code: 'PageDown', vk: 34 },
  Home: { code: 'Home', vk: 36 },
  End: { code: 'End', vk: 35 },
  ' ': { code: 'Space', vk: 32 }
};

/**
 * Create the CDP input event handlers.
 * @param deps
 */
export function useBrowserCdpInput(deps: BrowserInputDeps) {
  const { cdp, inputWidth, getChannel } = deps;

  /**
   * The page's own CSS coordinates for a pointer / wheel event on the picture.
   * @param event
   * @param target
   */
  function pageCoords(event: PointerEvent | WheelEvent, target: HTMLElement): { x: number; y: number } {
    const rect = target.getBoundingClientRect();
    const scale = rect.width > 0 ? rect.width / inputWidth() : 1;
    return { x: (event.clientX - rect.left) / scale, y: (event.clientY - rect.top) / scale };
  }

  /** Double-click detection (PointerEvent.detail is not reliable for this). */
  let lastClick = { at: 0, x: 0, y: 0 };

  /**
   * Forward one pointer event (double clicks become clickCount=2).
   * @param event
   * @param phase
   */
  function onPointer(event: PointerEvent, phase: 'down' | 'up' | 'move'): void {
    if (!cdp()) return;
    const target = event.currentTarget as HTMLElement;
    const { x, y } = pageCoords(event, target);
    let clickCount = 0;
    if (phase === 'down') {
      const now = Date.now();
      const closeToLast = Math.abs(x - lastClick.x) < 8 && Math.abs(y - lastClick.y) < 8;
      clickCount = now - lastClick.at < 400 && closeToLast ? 2 : 1;
      lastClick = { at: now, x, y };
      // A click must reach the panel's key handler too (focus follows the pointer).
      const surface = target.closest('[tabindex]') as HTMLElement | null;
      surface?.focus?.();
      event.preventDefault();
    }
    getChannel()?.send({
      event: 'input',
      kind: 'mouse',
      payload: {
        type: phase === 'down' ? 'mousePressed' : phase === 'up' ? 'mouseReleased' : 'mouseMoved',
        x,
        y,
        button: event.button === 2 ? 'right' : event.button === 1 ? 'middle' : 'left',
        buttons: event.buttons,
        clickCount,
        modifiers: modifierBits(event),
        pointerType: event.pointerType || 'mouse'
      }
    });
  }

  /**
   * Forward one wheel event (page coordinates, pixel deltas).
   * @param event
   */
  function onWheel(event: WheelEvent): void {
    if (!cdp()) return;
    const target = event.currentTarget as HTMLElement;
    const { x, y } = pageCoords(event, target);
    getChannel()?.send({
      event: 'input',
      kind: 'wheel',
      payload: { x, y, deltaX: event.deltaX, deltaY: event.deltaY, modifiers: modifierBits(event) }
    });
  }

  /**
   * Forward one key event; printable characters ride `text` so the page gets a char.
   * @param type
   * @param event
   */
  function sendKey(type: 'keyDown' | 'keyUp', event: KeyboardEvent): void {
    const special = SPECIAL_KEYS[event.key];
    const payload: Record<string, unknown> = {
      type,
      key: event.key,
      modifiers: modifierBits(event)
    };
    if (special) {
      payload.code = special.code;
      payload.windowsVirtualKeyCode = special.vk;
    } else if (event.key.length === 1) {
      payload.code = `Key${event.key.toUpperCase()}`;
      payload.windowsVirtualKeyCode = event.key.toUpperCase().charCodeAt(0);
      if (type === 'keyDown' && !event.ctrlKey && !event.metaKey) payload.text = event.key;
    }
    getChannel()?.send({ event: 'input', kind: 'key', payload });
  }

  function onKeyDown(event: KeyboardEvent): void {
    if (!cdp()) return;
    event.preventDefault();
    sendKey('keyDown', event);
  }

  function onKeyUp(event: KeyboardEvent): void {
    if (!cdp()) return;
    sendKey('keyUp', event);
  }

  return { onPointer, onWheel, onKeyDown, onKeyUp };
}
