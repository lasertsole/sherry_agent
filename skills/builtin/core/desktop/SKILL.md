---
name: desktop
description: Control native desktop applications — screenshot, accessibility tree, click, drag, type, keys and scroll. Use for native apps, never for web pages.
when_to_use: "When a task must operate a native desktop app: inspect its UI, click buttons, type into fields, or verify a window."
when_not_to_use: "For web pages (use browser); for shell commands (use terminal); for file edits (use file tools)."
scope: main_only
---

# Desktop (CUA)

The `desktop` tool is opt-in (`SHERRY_DESKTOP_AGENT_ENABLED=1`). It controls the
host's real desktop, so **the user sees every action**. Ask before acting on an
unfamiliar window; the tool requests approval on first use per session.

Actions: `screenshot` · `get_state` · `click` · `drag` · `type` · `press_key` ·
`scroll` · `list_apps` · `list_windows` · `focus_app` · `set_value` ·
`check_state`.

## Loop: target → observe → act → verify

1. `list_windows(app="<window title>")` or `focus_app(app=...)` — target the
   named window first; `list_windows` needs `app` (a title substring is fine).
2. If the accessibility backend is active: `get_state(app=...)` exposes
   `[e1]` elements; click by `index` and edit with `set_value`/`check_state`.
3. On Linux pixel fallback (no `pyatspi`): `get_state` has no tree; use
   `screenshot` + coordinates, `type`, `press_key`, `scroll`.
4. Verify with the smallest check (state/screenshot/file verifier), then stop.

## Pixel-mode rules

- State-changing actions return a fresh screenshot when `auto_screenshot` is
  on; do not add a redundant screenshot after every action.
- Scroll in a few deliberate steps (or use `Ctrl+End`/`PageDown`), not many
  tiny increments; read the result before acting again.
- Do not open a terminal/file manager or use shell/file tools to verify a GUI
  task; the task's verifier owns completion.
- `drag` needs `from_index`+`to_index` or all four coordinates.
- `scroll` takes `direction` and `amount` (1–50); `click` by `index` needs `app`.

## Safety

Never use desktop control to bypass an application's own confirmation dialog,
and never type credentials into an app the user did not name. Prefer `browser`
for anything that lives in a page.
