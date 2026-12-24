---
name: browser
description: Drive the session's real browser (the Browser Toolbox panel) — open pages, read them as text, click and type, screenshot when layout matters. Use it for any task that needs a LIVE web page instead of web(search) snippets.
when_to_use: "When a task needs a live page: inspecting rendered UI, logging in, clicking or typing, or verifying an app."
when_not_to_use: "When web(search) snippets or web(fetch) text already answer it; not for unattended scraping at scale."
scope: main_only
---

# Browser

The session's browser is a real Chromium page, shown in the right sidebar's
Browser Toolbox panel. **The user sees the same page and can take over at any
moment** — your clicks and theirs land on the same tab. Treat it like a pair
programming session: act in small, verifiable steps.

The tool family: `browser(action="navigate"|"snapshot"|"click"|"type"|"press"|"scroll"|"screenshot"|"console"|"network"|"hover"|"select"|"check"|"drag"|"upload"|"wait"|"get"|"check_state")`
(+ `browser_evaluate`, a separate tool present only when the escape hatch is enabled).

## The loop that works: snapshot → act → verify

1. `browser(action="navigate", url=...)` — opens the page (the first call creates it).
2. `browser(action="snapshot")` — read the page: its text, plus interactive elements
   numbered `[e1] [e2] …`. **This is how you see the page.**
3. Act on a ref: `browser(action="click", ref="e5")`,
   `browser(action="type", text=…, ref="e3")`.
4. After any page-changing action, snapshot again before deciding the next
   step — do not act twice on one snapshot.

## Rules that save the most time

- **Shadow DOM and same-origin iframes are included.** The snapshot sees controls
  inside open shadow roots and same-origin frames; refs work the same in all
  three. A CROSS-ORIGIN iframe's content is not visible — open its URL directly
  if you need it.
- **Refs die on navigation** (and often after a click that reloads or reroutes).
  An `unknown ref` error means exactly one thing: take a fresh snapshot.
- **Text beats screenshots.** The snapshot's text is the readable page content
  and its element list gives you the handles; screenshots cost far more tokens
  and are for layout/visual questions only ("does it overlap", "what does the
  icon look like"). When you do need to look at one, `browser(action="screenshot")`
  returns the image ITSELF when the serving model reads images natively — look
  at it directly, never route that through a skill; when the result is the
  saved PNG path instead (a model without native vision), view it with the
  `image_to_text` skill (run its script via the `terminal` tool).
- **Scroll, don't demand.** Long pages are truncated in the snapshot; scroll
  (`browser(action="scroll", delta_y=600)`) and snapshot again rather than
  retrying with a huge `max_elements`.
- **Search boxes**: `browser(action="type", text="…", ref="e2", submit=True)`
  presses Enter for you.
- **Forms**: type into refs in order, then click the submit ref and snapshot to
  confirm what happened (a validation error is a normal outcome).
- **Cookies/login walls are the user's calls.** When a page demands credentials
  or a CAPTCHA, stop and ask (the `question` tool) — the user can take the page
  over in the panel and log in themselves; their session persists in the
  browser profile.
- **Multi-step flows**: one snapshot, one action, one verify. If two actions
  need the same knowledge, you are missing a snapshot in between.

## Element verbs beyond click/type

Snapshot refs drive the whole surface; each call is one small, verifiable step:

- `browser(action="hover", ref="e3")` — reveal a hover menu / tooltip before
  clicking its items.
- `browser(action="select", ref="e5", value="b")` — choose a native `<select>`
  option by value, visible label (`option_label`), or zero-based index
  (`option_index`). For a custom (non-`<select>`) dropdown, click it and then
  click the option.
- `browser(action="check", ref="e2", checked=true)` — toggle a checkbox (or
  check a radio; a radio cannot be unchecked directly — pick another radio).
- `browser(action="drag", ref="e1", target_ref="e4")` — pointer drag between two
  refs. HTML5 dragstart/drop handlers may not fire.
- `browser(action="upload", ref="e6", files=["/abs/path.pdf"])` — attach local
  files to a file input without an OS dialog. Each path must exist inside the
  session's project directory, its session directory, or the app's temp dir
  (an upload sends content to the page, so other paths are refused).
- `browser(action="wait", wait_text="Done", timeout_s=10)` — wait for visible
  text (or `ref=` / `wait_selector="#results"`) when the page loads content
  asynchronously after click/navigate.
- `browser(action="get", ref="e3", get_target="text")` — read one property:
  text / html / value / attr (+`attr="href"`) / rect / all.
- `browser(action="check_state", ref="e2", state_target="checked")` — verify a
  boolean state (visible, hidden, enabled, disabled, checked, unchecked,
  editable, focused) before acting.

The operator can enable `SHERRY_BROWSER_AUTO_SCREENSHOT=1`: every page-changing
verb's answer then carries a fresh capture, so you do not need a separate
screenshot after each click.

## Debugging the page (console + failed requests)

The browser records what the page actually did while it was loaded:

- `browser(action="console", level="error")` — console errors and uncaught JS
  exceptions, with their stack. `level` accepts all / error / warn / info /
  debug; exceptions count as error.
- `browser(action="network", min_status=400)` — failed HTTP responses,
  requests that never completed (DNS/TLS/refused/aborted), and WebSocket
  connections (one row each: handshake status, lifecycle phase, frame counts).
  Only URL, status, phase and counts are kept; never headers, bodies or frame
  payloads.

Both buffers are cleared by a navigation (that is the diagnosis: "what happened
since this load"). A typical frontend loop: edit the code, `navigate`/reload,
then read `console`/`network` and fix the first real error. If the tools answer
"capture is disabled", the operator set `SHERRY_BROWSER_DEBUG_CAPTURE=0`; do not
invent console output.

## Escape hatch (`browser_evaluate`, when enabled)

For what the typed tools cannot express: extracting a table as JSON, reading a
computed value, scrolling inside an inner container. It runs in the page and
can change it — same caution as clicking. Prefer a snapshot when it suffices.

## When this feature is off

The tools above simply do not exist (the feature is opt-in and off by default).
Do not pretend to browse: say the browser feature is disabled and that turning
it on is `SHERRY_BROWSER_AGENT_ENABLED=1` plus a server restart.
