"""JavaScript templates and small pure helpers for the browser verbs."""

from __future__ import annotations

import json
import struct
from typing import Any

from pub.func.message.text_limits import MAX_INLINE_TEXT_CHARS

_SNAPSHOT_JS = r"""
(() => {
  const MAX = __MAX_ELEMENTS__;
  const MAXTEXT = __MAX_TEXT__;
  const winOf = (el) => (el.ownerDocument && el.ownerDocument.defaultView) || null;
  const visible = (el) => {
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return false;
    const win = winOf(el);
    const style = win ? win.getComputedStyle(el) : null;
    if (!style) return true;
    return style.visibility !== 'hidden' && style.display !== 'none';
  };
  // One step per root hop: ``root.querySelectorAll(tag)[index]`` reproduces the
  // element inside that root; ``descend`` is how to enter the NEXT root (the
  // host's shadowRoot, or a same-origin frame's contentDocument).
  const deepPathOf = (el) => {
    const chain = [];
    let node = el;
    let descend = null;
    while (node && node.nodeType === 1) {
      const root = node.getRootNode();
      const tag = node.tagName.toLowerCase();
      const pool = root.querySelectorAll ? root.querySelectorAll(tag) : null;
      const index = pool ? Array.prototype.indexOf.call(pool, node) : -1;
      if (index < 0) return null;
      chain.push({tag, index, descend});
      descend = null;
      if (root.nodeType === 11 && root.host) {
        node = root.host;
        descend = 'shadow';
      } else if (root.nodeType === 9 && root.defaultView && root.defaultView.frameElement) {
        node = root.defaultView.frameElement;
        descend = 'frame';
      } else {
        break;
      }
    }
    return chain.reverse();
  };
  const nameOf = (el) => String(
    el.getAttribute('aria-label') || el.getAttribute('placeholder') ||
    el.getAttribute('alt') || el.innerText || el.value ||
    el.getAttribute('title') || ''
  ).trim().replace(/\s+/g, ' ').slice(0, 140);
  const SELECTOR = 'a,button,input,select,textarea,summary,' +
    '[role="button"],[role="link"],[role="tab"],[role="menuitem"],' +
    '[contenteditable="true"],[onclick]';
  const elements = [];
  let truncated = false;
  let count = 0;
  // Breadth-first over the accessible roots: the top document first (so a
  // plain page's refs keep their order), then each same-origin frame and each
  // open shadow root in document order.
  const roots = [document];
  const seen = new Set();
  for (let i = 0; i < roots.length && !truncated; i += 1) {
    const root = roots[i];
    if (!root || seen.has(root)) continue;
    seen.add(root);
    for (const el of root.querySelectorAll(SELECTOR)) {
      if (!visible(el)) continue;
      const path = deepPathOf(el);
      if (!path) continue;
      if (count >= MAX) { truncated = true; break; }
      count += 1;
      elements.push({
        ref: 'e' + count,
        path,
        tag: el.tagName.toLowerCase(),
        type: el.type || null,
        role: el.getAttribute('role') || null,
        name: nameOf(el),
        value: (typeof el.value === 'string') ? el.value.slice(0, 140) : null,
        href: el.href ? String(el.href).slice(0, 300) : null,
        checked: (typeof el.checked === 'boolean') ? el.checked : null,
      });
    }
    if (truncated) break;
    for (const frame of root.querySelectorAll('iframe,frame')) {
      let doc = null;
      try { doc = frame.contentDocument; } catch (e) { doc = null; }
      if (doc) roots.push(doc);
    }
    for (const node of root.querySelectorAll('*')) {
      if (node.shadowRoot && !seen.has(node.shadowRoot)) roots.push(node.shadowRoot);
    }
  }
  const text = String(document.body ? document.body.innerText : '')
    .replace(/\n{3,}/g, '\n\n').slice(0, MAXTEXT);
  return JSON.stringify({
    url: location.href,
    title: document.title,
    text,
    elements,
    truncated,
  });
})()
"""

#: Resolves a snapshot ref's ``path`` chain to its element. Used by every
#: element verb and by ``drag``'s target, so a ref works across an open shadow
#: boundary and a same-origin frame exactly like one in the top document.
_DEEP_RESOLVE_JS = (
    "(function(chain){ let root = document; let el = null;"
    " for (const step of chain) {"
    "   if (!root || !root.querySelectorAll) return null;"
    "   const pool = root.querySelectorAll(step.tag);"
    "   el = pool[step.index] || null;"
    "   if (!el) return null;"
    "   if (step.descend === 'shadow') root = el.shadowRoot;"
    "   else if (step.descend === 'frame') {"
    "     try { root = el.contentDocument; } catch (e) { root = null; }"
    "   } else root = null;"
    " }"
    " return el; })"
)

#: Element-verb JS bodies. Each runs inside ``_eval_element``'s wrapper with
#: ``el`` bound to the snapshot ref's element; ``__TOKEN__`` placeholders are
#: filled by :func:`_render_js` (JSON-encoded) and every body returns ONE JSON
#: string. Keeping them here (instead of inline f-strings per verb) is what
#: makes the per-verb code readable and reviewable.
_ELEMENT_CLICK_JS = (
    " el.scrollIntoView({block:'center', inline:'center'}); el.click();"
    " return JSON.stringify({ok:true, tag: String(el.tagName).toLowerCase(),"
    " text: String(el.innerText || el.value || '').trim().slice(0,120)});"
)
#: Centre of a node in the TOP document's viewport coordinates. Scrolling runs
#: OUTERMOST frame first (scrolling an outer frame moves the inner frame's rect)
#: and every frame rect is measured AFTER all scrolling, so the accumulated
#: offset can never be stale. Shadow content needs no offset (it shares its
#: host's viewport). Returns ``{x, y}`` from inside a ``(node) => { … }`` body.
_TOP_VIEWPORT_POINT_JS = (
    " const frames = [];"
    " let win = node.ownerDocument && node.ownerDocument.defaultView;"
    " while (win && win.frameElement) {"
    "   frames.push(win.frameElement);"
    "   win = win.frameElement.ownerDocument.defaultView;"
    " }"
    " for (let i = frames.length - 1; i >= 0; i -= 1)"
    "   frames[i].scrollIntoView({block:'center', inline:'center'});"
    " node.scrollIntoView({block:'center', inline:'center'});"
    " const r = node.getBoundingClientRect();"
    " let x = r.left + r.width / 2, y = r.top + r.height / 2;"
    " for (const fr of frames) {"
    "   const frr = fr.getBoundingClientRect();"
    "   x += frr.left + fr.clientLeft; y += frr.top + fr.clientTop;"
    " }"
    " return {x, y};"
)
_ELEMENT_POINT_JS = (
    " const vp = (node) => {" + _TOP_VIEWPORT_POINT_JS + " };"
    " const p = vp(el);"
    " return JSON.stringify({ok:true, x: p.x, y: p.y,"
    " tag: String(el.tagName).toLowerCase()});"
)
_ELEMENT_SELECT_JS = (
    " if (String(el.tagName).toLowerCase() !== 'select')"
    "   return JSON.stringify({ok:false, reason:'not a <select> element'});"
    " el.scrollIntoView({block:'center', inline:'center'});"
    " const wanted = __VALUE__;"
    " const wantedLabel = __LABEL__;"
    " const wantedIndex = __INDEX__;"
    " const options = Array.from(el.options || []);"
    " let hit = null;"
    " if (wantedIndex !== null) hit = options[wantedIndex] || null;"
    " else if (wanted !== null) hit = options.find(o => o.value === wanted) || null;"
    " else if (wantedLabel !== null)"
    "   hit = options.find(o => String(o.label || o.text || '').trim() === wantedLabel)"
    "      || null;"
    " if (!hit) return JSON.stringify({ok:false, reason:'no matching option',"
    " count: options.length});"
    " if (!el.multiple) for (const o of options) o.selected = false;"
    " hit.selected = true;"
    " el.dispatchEvent(new Event('input', {bubbles:true}));"
    " el.dispatchEvent(new Event('change', {bubbles:true}));"
    " return JSON.stringify({ok:true, value: hit.value,"
    " label: String(hit.label || hit.text || '').trim()});"
)
_ELEMENT_CHECK_JS = (
    " const tag = String(el.tagName).toLowerCase();"
    " const type = String(el.type || '').toLowerCase();"
    " if (tag !== 'input' || (type !== 'checkbox' && type !== 'radio'))"
    "   return JSON.stringify({ok:false, reason:'not a checkbox or radio'});"
    " const want = __CHECKED__;"
    " if (el.checked === want) return JSON.stringify({ok:true, checked: el.checked,"
    " changed: false});"
    " if (type === 'radio' && !want)"
    "   return JSON.stringify({ok:false, reason:'a radio cannot be unchecked directly'});"
    " el.scrollIntoView({block:'center', inline:'center'});"
    " el.click();"
    " return JSON.stringify({ok:true, checked: el.checked, changed: true});"
)
_ELEMENT_DRAG_JS = (
    " const vp = (node) => {" + _TOP_VIEWPORT_POINT_JS + " };"
    " const tgt = __TARGET_EXPR__;"
    " if (!tgt) return JSON.stringify({ok:false, reason:'target missing'});"
    " const a = vp(el);"
    " const b = vp(tgt);"
    " const visible = a.x >= 0 && a.y >= 0 && a.x <= innerWidth && a.y <= innerHeight;"
    " if (!visible) return JSON.stringify({ok:false,"
    "   reason:'the drag source is outside the viewport'});"
    " return JSON.stringify({ok:true, sx: a.x, sy: a.y, tx: b.x, ty: b.y});"
)
_ELEMENT_INFO_JS = (
    " const r = el.getBoundingClientRect();"
    " const limit = __LIMIT__;"
    " const attrName = __ATTR__;"
    " return JSON.stringify({ok:true, url: location.href,"
    " text: String(el.innerText || el.textContent || '').slice(0, limit),"
    " html: String(el.outerHTML || '').slice(0, limit),"
    " value: el.value === undefined ? null : String(el.value),"
    " attr: attrName === null ? null : el.getAttribute(attrName),"
    " rect: {x: r.left, y: r.top, width: r.width, height: r.height},"
    " tag: String(el.tagName).toLowerCase()});"
)
_ELEMENT_STATE_JS = (
    " const r = el.getBoundingClientRect();"
    " const win = el.ownerDocument && el.ownerDocument.defaultView;"
    " const cs = win ? win.getComputedStyle(el) : getComputedStyle(el);"
    " const visible = !!(r.width && r.height)"
    "   && cs.visibility !== 'hidden' && cs.display !== 'none';"
    " const tag = String(el.tagName).toLowerCase();"
    " const editable = !el.disabled && !el.readOnly"
    "   && (tag === 'input' || tag === 'textarea' || el.isContentEditable);"
    " const states = {visible: visible, hidden: !visible,"
    "   enabled: !el.disabled, disabled: !!el.disabled,"
    "   checked: !!el.checked, unchecked: !el.checked,"
    "   editable: editable,"
    "   focused: !!(el.ownerDocument && el.ownerDocument.activeElement === el)};"
    " const wanted = __STATE__;"
    " return JSON.stringify({ok:true, value: !!states[wanted]});"
)

#: Wait conditions, evaluated through ``_eval_raw`` (no element ref binding).
#: A ref-based wait; ``__REF_EXPR__`` is the ref's expression (a chain resolver
#: or a legacy xpath), so it works on deep elements like every other verb.
_WAIT_VISIBLE_JS = (
    "(() => { const el = __REF_EXPR__;"
    " if (!el) return false; const r = el.getBoundingClientRect();"
    " const win = el.ownerDocument && el.ownerDocument.defaultView;"
    " const cs = win ? win.getComputedStyle(el) : getComputedStyle(el);"
    " return !!(r.width && r.height) && cs.visibility !== 'hidden'"
    "   && cs.display !== 'none'; })()"
)
_WAIT_SELECTOR_JS = (
    "(() => { const el = document.querySelector(__SELECTOR__);"
    " if (!el) return false; const r = el.getBoundingClientRect();"
    " const cs = getComputedStyle(el);"
    " return !!(r.width && r.height) && cs.visibility !== 'hidden'"
    "   && cs.display !== 'none'; })()"
)
_WAIT_TEXT_JS = "(() => document.body && document.body.innerText.includes(__TEXT__))()"


def _render_js(template: str, **values: Any) -> str:
    """Fill ``__TOKEN__`` placeholders with JSON-encoded values.

    JSON encoding (not ``str``) is what keeps a user-supplied selector, label
    or text from breaking out of its JS string literal.
    """
    for key, value in values.items():
        template = template.replace(f"__{key.upper()}__", json.dumps(value))
    return template


#: Key name -> (code, windowsVirtualKeyCode). Enough for the form/scroll verbs.
_KEY_TABLE: dict[str, tuple[str, int]] = {
    "Enter": ("Enter", 13),
    "Tab": ("Tab", 9),
    "Escape": ("Escape", 27),
    "Backspace": ("Backspace", 8),
    "Delete": ("Delete", 46),
    "ArrowUp": ("ArrowUp", 38),
    "ArrowDown": ("ArrowDown", 40),
    "ArrowLeft": ("ArrowLeft", 37),
    "ArrowRight": ("ArrowRight", 39),
    "PageUp": ("PageUp", 33),
    "PageDown": ("PageDown", 34),
    "Home": ("Home", 36),
    "End": ("End", 35),
    "Space": ("Space", 32),
}

#: Payload keys each raw input kind may carry (anything else is dropped).
_INPUT_KEYS: dict[str, tuple[str, ...]] = {
    "mouse": ("type", "x", "y", "button", "clickCount", "modifiers", "buttons", "pointerType"),
    "wheel": ("x", "y", "deltaX", "deltaY", "modifiers"),
    "key": (
        "type",
        "key",
        "code",
        "text",
        "windowsVirtualKeyCode",
        "nativeVirtualKeyCode",
        "modifiers",
        "autoRepeat",
    ),
}

#: Longest JSON-serialized evaluate result served back (BROWSER_AGENT cap).
_EVALUATE_MAX_CHARS = MAX_INLINE_TEXT_CHARS


def _png_size(png: bytes) -> tuple[int, int] | None:
    """Width/height from a PNG IHDR, or ``None`` when the bytes are not a PNG."""
    if len(png) < 24 or png[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    width, height = struct.unpack(">II", png[16:24])
    return width, height
