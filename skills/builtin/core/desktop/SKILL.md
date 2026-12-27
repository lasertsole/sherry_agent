---
name: desktop
description: Control native desktop applications — screenshot, read the accessibility tree, click, drag, type and press keys. Use for native apps, never for web pages.
when_to_use: "When a task must operate a native desktop app: inspect its UI, click buttons, type into fields, or verify a window."
when_not_to_use: "For web pages (use browser); for shell commands (use terminal); for file edits (use file tools)."
scope: main_only
---

# Desktop (CUA)

The `desktop` tool is opt-in (`SHERRY_DESKTOP_AGENT_ENABLED=1`). It controls the
host's real desktop, so **the user sees every action**. Ask before acting on an
unfamiliar window; the tool itself requests approval on first use per session.

`desktop(action="screenshot"|"get_state"|"click"|"drag"|"type"|"press_key"|"scroll"|"list_apps"|"list_windows"|"focus_app"|"set_value"|"check_state")`

## The loop: observe → act → verify

1. `desktop(action="list_apps")` — find the application.
2. `desktop(action="get_state", app="Notes")` — read `[e1]`, `[e2]`, … elements.
3. Act: `desktop(action="click", app="Notes", index=3)` or by coordinates.
4. Verify with another `get_state` or `screenshot`.

## Semantic layer and pixel fallback

`get_state`, `set_value`, `check_state` and element-index clicks need the
platform accessibility backend (`pywinauto` on Windows, `atomacos` on macOS,
`pyatspi` on Linux). If it is unavailable the tool falls back to `mss` +
`pyautogui` + `pynput`: screenshots and coordinate/keyboard verbs still work,
but semantic verbs answer with a readable error. macOS requires Accessibility
and Screen Recording permission in System Settings.

## Safety

Never use desktop control to bypass an application's own confirmation dialog,
and never type credentials into an app the user did not name. Prefer
`browser` for anything that lives in a page.
