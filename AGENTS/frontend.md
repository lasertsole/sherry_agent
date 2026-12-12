# Frontend

Part of [AGENTS.md](../AGENTS.md) index.

Shell layout, chat surfaces, floating windows, shortcuts, search, voice input, onboarding and the desktop window frame.

## First-Run Onboarding (`OnboardingDialog.vue` / `use-app-flags.ts`)

A four-step tour (welcome → preset → core controls → ready) shown once per INSTALL, not once per visit: the shell checks `onboarding_completed` at boot and the tour writes it on BOTH exits (Get started and Skip). The flag lives in Dexie (`appFlags`, schema v6, via the `readAppFlag`/`writeAppFlag` wrappers) with a **localStorage mirror** that is read FIRST — a browser whose IndexedDB is blocked (hardened profile, private mode) would otherwise resurrect the tour on every entry, which is exactly the failure the mirror prevents; a failed write to either store never throws.

`createSessionFromPreset` (`persona-catalog.ts`) is the ONE session-creation orchestration the tour and `NewSessionPresetDialog.confirm()` share (apply preset → bind preset → character snapshot → placeholder meta → `session:created` → `localePath('/home/<sid>')`); the caller injects `ensureCharacter` (the page's helper) so the catalogue module never imports a component. Skip records the flag and opens the ordinary preset dialog (the previous first-run behavior); a failed Get started keeps the dialog open, shows the error and leaves the flag UNSET so the tour returns next boot. The dialog is not mask/Esc dismissable (no stray click can silently drop the user into an empty UI).

## Desktop Window Frame (`TitleBar.vue` / `common/titlebar.ts`)

The Tauri shell runs undecorated (`decorations:false` in `tauri.conf.json`, with start-dragging/minimize/maximize/close window permissions in `capabilities/default.json`). ONE `TitleBar.vue` is mounted in `layouts/default.vue` at `z-60`, height 36 px: its left edge is the sidebar width only on `/home` with the left sidebar expanded and the right sidebar not maximized, otherwise 0. The middle+right content gets a matching `padding-top` (persisted in `content-shell`), the left sidebar stays full height, the right sidebar's maximized overlay starts at `top:36px`, and the floating-window slot/clamp/anchors plus the input-only pill stay below the bar. The Web build renders no titlebar and uses zero inset. The drag region is EMPTY (no title text). On Windows/Linux the three controls render inline 10x10 SVG glyphs (line / square / two overlapping squares / X) with `stroke="currentColor"`, matching the OS titlebar; macOS keeps the PrimeIcons traffic-light path. The close button calls the SAME Rust `CloseRequested` → `close_ack` → `CloseToTrayDialog` flow as the OS button; minimize/maximize use the Tauri window plugin.

## Composer Input Triggers (`inputBox.vue` / `use-input-trigger.ts`)

The composer keeps its contenteditable + atomic-chip architecture. `$` opens the skill picker (`GET /skills`, filtered to `active !== false` and non-`subagent_only`), `/` opens the command picker (custom Markdown commands from `GET /commands?session_id=…` plus the existing command registry), and the `+` button opens ONE menu: image / audio / video upload (the old toolbar `MediaMenu` was removed, merged here), a generic OS file picker (hidden `<input type="file" multiple>`, files ride the existing base64 `selectedImages` pipeline), then the skill / command pickers. The left file tree is still reachable from the sidebar's Files nav icon and from `@` mentions; the `+` menu no longer switches the sidebar. `use-input-trigger.ts` detects a trigger only at the start of the input or after whitespace (with `¥`/`￥` normalized to `$`), skips pasted `<pre>`/`<code>`, and filters by prefix/substring/description. A selected skill inserts a `skill-mention-chip`; `extractTextForSend` emits `$name` and the stable `## Skill References` prompt block tells the agent to `skill_view` it. A custom command with `argument-hint` collects its arguments in the panel, then inserts a `command-mention-chip` whose `data-command-body` carries the expanded template (`$ARGUMENTS` substituted); built-ins execute their registry handler and insert nothing. No shell expansion. Tests: `use-input-trigger.test.ts`, the composer integration suite, and `tests/server/service/test_custom_commands_service.py`.

## Keyboard Shortcuts (`use-shortcuts.ts` / `client/app/plugins/shortcuts.ts` / `ShortcutSettingsSection.vue`)

One binding table (`SHORTCUT_BINDINGS`) declares every chord with its built-in default; the EFFECTIVE chord is `overrides[id] ?? default`, so a rebind needs no re-registration. Two scopes with different owners:

- **composer** (`send-message` Enter, `history-prev`/`history-next` ↑/↓, `cancel-input` Esc): `inputBox.vue` carries ONE `@keydown.stop="onComposerKeydown"` and matches with `matchesBinding(event, id)` — the compile-time `.enter/.up/.down/.escape` modifiers are gone. A matching chord is `preventDefault`ed and dispatched; everything else FALLS THROUGH, which is what keeps Shift+Enter's native newline and typing intact (`@keydown.stop` without `.prevent`). The defaults reproduce the old modifiers byte-for-byte.
- **global / navigation** (`command-palette` Ctrl+K, `find-in-conversation` Ctrl+Shift+F, `new-session` Ctrl+N, `toggle-sidebar` Ctrl+B): ONE document listener installed by `client/app/plugins/shortcuts.ts`, which also loads the overrides at boot. Each owner registers its ACTION with `registerGlobalHandler(id, fn)` — the shell owns palette/new-session/toggle-sidebar, a session page owns find-in-conversation (registered on activation, released on deactivation; the registry is last-writer-wins, and `unregisterGlobalHandler(id, fn)` only removes a handler its caller still owns, so a cached page cannot unhook the visible one).

`ctrl` means the platform PRIMARY modifier: `comboFromEvent` folds Cmd into it, so one table serves macOS and Windows/Linux, and `formatCombo` renders ⌘⇧F vs Ctrl+Shift+F (the send button's tooltip is built from it, so it follows a rebind). Overrides persist in Dexie (`shortcuts` table, schema v5) as `{id, keys}` JSON; deleting the row restores the default.

The UI is the **Shortcuts tab of Menu → System Config** (`ShortcutSettingsSection.vue`, appended LAST in `ConfigPanel.vue`; the panel now drives tabs by `TAB_ORDER` VALUE instead of hard-coded indices, so the memory-settings tab could move out to the memory panel, and it saves on its own like the language tab). Capture runs as a WINDOW CAPTURE-PHASE listener with `stopImmediatePropagation`, so the chord being recorded never reaches the app's dispatcher (recording Ctrl+K must not open the palette); Esc cancels the capture, a bare modifier is ignored, a chord another binding already owns is refused (red "Conflicts with X, not saved") and the row stays in capture.

Not migrated on purpose: component-local `@keydown` on list items / overlays (they are internal UI interactions, not user-rebindable commands) and `BrowserPanel`'s CDP key forwarding.

## In-Conversation Search (`use-conversation-find.ts` / `ConversationFindBar.vue`)

Ctrl/Cmd+Shift+F opens a floating find bar over the chat. It searches the LOADED transcript (`chatMessages`), never the DOM: a turn's tool cards and intermediate text sit folded behind the final answer, and virtual rows outside the window are not mounted at all, so the in-memory list is the only complete view of what the reader can reach. Matching is plain case-insensitive substring per message with one entry per OCCURRENCE (a message may hold several), stepping wraps at both ends, and a query with no hits reads `0/0` with a red box and disabled arrows — an empty query cannot throw. The scan is debounced 300 ms in ChatBox, not in the bar: the bar's input must stay instant while the walk is O(N) over up to `MAX_LOADED_ROWS` (400) rows.

- The bar (`components/chat/ConversationFindBar.vue`) is a controlled view: query, matches and index belong to `useConversationFind`; the bar owns only its draft string and focuses/selects itself on open. It is absolutely positioned over the list so opening it never re-flows a single virtual row.
- The PAGE owns the gesture (`index/[sid].vue::onFindKeydown`, window listener): every KeepAlive-cached session keeps a ChatBox mounted, so a per-instance listener would open a bar in a session the reader cannot see — the handler answers only while the page's `isActive` is true. ChatBox exposes `openFind()`; Enter/Shift+Enter and the arrows step, Esc closes and forgets the query.
- A jump (`revealMessage`) does what `scrollToMessage` already did (scroll the row in, ring it for 2.4 s) plus two things it needed: it expands the target turn's FOLD (`expandedTurnHistory.add(fold.key)` — otherwise a match in folded history would be ringed on a row the fold hides) and it expands the target tool card. The ring is drawn on the message BUBBLE as well (`ring-2 ring-theme-main/50`): `focusedMessageId` used to have a visible effect on tool cards only, so a text match in an answer would have landed with no marker at all.
- A match in a row the memory cap already RELEASED is not in `chatMessages` any more: `jumpToMatch` therefore asks the page for `resetExhausted()` + `loadOlderHistory()` once and retries; no row growth ⇒ give up (the occurrence no longer exists anywhere the reader can scroll to).
- Labels are the central `chatFind.*` keys (four languages). Deliberately NOT done: regex, cross-session search, searching tool args/results, and the plan's advanced full-text `<mark>` highlighting (markdown output makes DOM text-node mapping non-trivial) — the MVP marks the current match by the ring alone.

## Floating Conversation Column (`index.vue` / `common/floating-window.ts` / `stores/chat-float.ts`)

The middle column can leave the shell's flex row and become a draggable window (ZCode's side-pane full-view float applied to the conversation). Entry is the toolbar button IMMEDIATELY RIGHT of the collapse-left button, shown only at viewport ≥ 640px; the same button toggles back, and the window's own header carries an explicit Restore button. While the window is out, BOTH sidebar collapse buttons (left and right) are hidden — the window owns its restore control; Ctrl+B still closes it and collapses the left column.

- **Three presentations**: `docked` / `floating` / `input-only` (plus the existing `hidden` column state). `chatFloat` (`floating` + `anchor` + user `width`/`height` + `collapsed`, persisted to localStorage) is the only state; the middle column binds `data-presentation`, class `fixed` vs `relative` (never both — same-specificity Tailwind utilities) and `minWidth: 0` while floating (the 35% viewport floor would otherwise win over the computed width).
- **Single instance**: the same middle-column DOM and the KeepAlive'd session page relocate, never remount — draft, scroll, streaming turn and HITL survive. No Teleport (moving scrollable DOM resets the scroll position).
- **Geometry** (`common/floating-window.ts`, pure functions): the default size is 45% × 78% of the shell clamped to 480–760 × 420–820; a user-resized size uses the wider drag band 360–1200 × 260–900, always clamped to the slot; 16px margin, 9 anchors (default `center`); drag threshold 4px; drag positions coalesce through one rAF into a `shallowRef`; release snaps to the nearest anchor. The anchor and the size are stored; a resize also keeps a transient top-left (it wins over the anchor until the next header drag).
- **Edge resize**: three thin grips — left/right change the width (the opposite edge stays put), the bottom changes the height. The collapsed toggle-state is separate from the size.
- **Input-only bar**: dragging the bottom edge below the 260px expanded minimum snaps to the input-only presentation — the window height becomes the measured composer dock (`[data-test="chat-composer-dock"]` in `[sid].vue`, which wraps the attachment previews, HITL/edit banners and the input box), the float header AND the shell toolbar unmount, and the composer's bottom stays where it was. The normal window's header carries a one-click Collapse to input bar button (next to Restore), and a visible Expand conversation pill just above the bar is the way back (bottom-anchored, restoring the stored/default height). Width/height/collapsed persist across reloads; docking resets `collapsed` so the next open is the normal window.
- **Side columns**: the right column absorbs the middle column's freed width whenever it is EXPANDED; the left column keeps its stored width (only a left column with no right column beside it grows into the space; neither expanded → nothing grows; a maximized right panel counts as unexpanded). `extraWidth` props add it to the rendered width only — no store is written, so docking restores both columns exactly. A side's resize grip hides while it carries a share.
- **Auto-collapse** is suspended while floating (`useAutoCollapse`'s `isSuspended`); docking calls its returned `measure()` after the layout settles (the resize path was paused).
- **Right sidebar maximize linkage**: maximising auto-floats the conversation. At the moment it expands, capture `{leftExpanded, middleFloating}` BEFORE floating; on restore keep floating only when the left was expanded AND the conversation was already floating, otherwise dock. The snapshot is transient (not persisted); a boot with a persisted `maximized` uses the boot state as the snapshot, and the maximize path calls `expand()` so a persisted collapsed flag cannot leave an empty overlay with no restore button.
- **Clipping**: the floating root must NOT use `overflow-hidden` — the composer toolbar's upward `ToolbarPopover` panels (`absolute z-50`) would be cut; rounded corners come from the root background plus the header. The chat's own scroller keeps its own overflow.
- **Stacking**: the window sits at `z-50`, ABOVE the right sidebar's maximized overlay (`z-40`), so it stays visible while that panel covers the shell. Its own toolbar popovers (`z-50`) are inside the window's stacking context; PrimeVue dialogs/menus are teleported to the body and stay above both.
- A boot with `floating` persisted restores the window; the maximize watcher's restore branch ignores its initial `false` (no snapshot), or every reload would dock it.

## Voice Input (`use-voice-input.ts` / `server/service/audio_transcribe_service.py`)

The composer's mic button (`inputBox.vue`, in the `sendActions` cluster) records,
transcribes and inserts the text at the caret — the whole flow lives inside
`inputBox.vue` (`insertVoiceText`, exposed beside `addQuoteChip`), so `[sid].vue`
and `SideChatPanel.vue` get it without wiring. **Capture** is `MediaRecorder`
(mime picked from an `isTypeSupported` chain: webm/opus → ogg/opus → mp4) with a
300 s auto-stop cap and a `<0.3 s` refuse; the blob is then decoded by the SAME
browser that recorded it (`AudioContext.decodeAudioData`) and re-encoded to a
16 kHz mono PCM16 WAV (`encodeWavPcm16` / `resampleLinear` / `mixdownToMono`).
The WAV detour is deliberate: the STT daemon's decode chain (soundfile →
audioread) cannot read webm/opus and the packaged backend ships no ffmpeg,
while a browser always decodes its own container — the server keeps zero
decode dependencies. **Transport** is one gateway proxy over the local FunASR
SenseVoice daemon (`skills/builtin/core/speech_to_text/scripts/server.py`,
`127.0.0.1:9011`, file-path contract, no CORS/auth — unreachable from a
browser): `POST /audio/transcribe` parks the upload under `TEMP_DIR`, drives
the daemon through the skill client's public aliases (`daemon_alive` /
`spawn_daemon` — one spawn implementation, one `.stt_daemon.pid`), and unlinks
the file; `GET /audio/transcribe/status` reports
`{model_dir_present, daemon_ready}`. **Availability is the weights**:
`MODELS_DIR/STT_model/model_weight` on disk gates RECORDING (there is no
auto-download and the `.env` `STT_*` keys have no consumers), while
`daemon_ready: false` is just "cold" — the daemon spawns on first use, so the
route answers a cold start with `503 {warming: true}` (the client retries for
~60 s) and a missing deployment with `503 {unavailable: true}`. `null`
availability (backend unreachable) keeps the button clickable so the first
attempt surfaces the real error. An UNCONFIGURED mic stays clickable too — a
disabled button cannot speak — so the click toasts `chatInput.voiceUnavailable`
and no recording starts; the tooltip carries the same text. Insertion failures
never touch the box's content; `chatInput.voice*` keys cover the four languages.

## System Notice — in-chat transient cards (`runtime/session/system_notice.py`)

The THIRD message kind between the two existing ones: a system-reminder is persisted and reaches the model AND the user (folded card); a dedicated WS panel frame is not persisted and drives a side panel; a **system notice** is not persisted but DOES land in the conversation as a transient card. The surface for external tools / CI / internal producers whose feedback belongs in the chat flow without polluting any history (no MesMemory, no checkpoint, no transcript row — a page refresh loses every notice by design).

- `push_system_notice(session_id, *, title, content, level, source)` validates (levels `info/success/warning/error/progress`, unknown → `info`; title 120 / content 2000 / source 64 chars) and rides `broadcast_to_session` — the SAME best-effort channel as `safety_filter`/`terminal_bg_exit`, so it reaches the per-session AGENT socket (frames never reach the fixed-`default` `/sessions/ws` push socket; the dispatch lives in `agent-socket-frames.ts`, not `ws.ts`). Failures are swallowed — a notice must never break its producer.
- Producers: the HTTP push endpoint `POST /sessions/notice` (body `{session_id, title, content?, level?, source?}`; registered in `server/trigger/http/__init__.py`) for tools that hold the gateway token but no websocket, and direct module calls from agent code. First consumer: the background-command watcher (`bg_registry._push_exit_notification`) pushes "Background {command} exited (code N)" / "was stopped" (`level` warning on failure, source `tool:terminal`) after the structured `terminal_bg_exit` frame — the panel badge + notification center keep the structured row, the card is what makes the completion visible in the CONVERSATION between turns.
- Client: `use-system-notice.ts` holds a process-level capped list (10, oldest dropped) of `{id, sessionId, title, content, level, source}`; `agent-socket-frames.ts` re-emits the full frame as `ws:system_notice`. `SystemNoticeStrip.vue` subscribes itself, filters by its `sessionId` prop BEFORE pushing (every mounted strip shares the list — a KeepAlive-cached page's strip never records another session's cards), and renders level-colored cards (icon + source tag + dismiss button, content over 240 chars folds behind a toggle) between the transcript and the composer dock — the plan's kill-criteria fallback position, since inserting into the virtualized message list would fight turn grouping. Mounted in `[sid].vue` (with the FROZEN `mySid`) and `SideChatPanel.vue`. Cards survive across turns (background commands finish BETWEEN turns — clearing at a turn boundary would lose them unread); dismissal is the user's action, a real unmount clears that session's cards, and a KeepAlive deactivation keeps them for the return. Component-local `systemNotice.*` i18n keys (four languages).
- Tests: `tests/runtime/test_system_notice.py`, `tests/server/trigger/http/test_system_notice_api.py`, client `use-system-notice.test.ts`, `agent-socket-frames.test.ts` (system_notice case), `SystemNoticeStrip.integration.test.ts`.

## Command Palette (`client/app/components/CommandPalette.vue`)

`Ctrl+K` / `Cmd+K` opens one searchable command list over the things the shell
already knows how to do. It is a thin layer over the existing command
registries, not a second dispatch table:

- `composables/use-command-registry.ts` — `CommandEntry {id, label, section,
  icon?, keywords?, handler}`, `registerStatic`/`registerStaticBatch` (a
  repeated id REPLACES, so a remount or a locale switch cannot duplicate rows),
  `setDynamicCommands`, scoring (exact 1000 > prefix > substring > keyword) and
  `highlightLabel` (escaped first, THEN the match is wrapped in `<mark>` — the
  label is user/page-provided text rendered through `v-html`).
- `pages/home/commands.ts` — the static half is DERIVED from `headerTools` /
  `toolboxTools` (the Menu grid is the source of truth, so a new tile appears in
  both), plus the notification bell and New chat; handlers call the existing
  `buildHomeToolbarCommands` registry and `useNewSessionStore().openDialog()`.
- The dynamic half (skill index + recent sessions) is pulled on every open and
  replaces the previous dynamic set.
- Search history is Dexie v4 (`commandHistory`, additive table; one row per
  command id, capped 50, newest first), rendered as Recently used on an empty query.
- The shell (`pages/home/index.vue`) mounts it, registers the static batch under
  a `watch(locale, …, {immediate: true})` (labels are resolved i18n text — a
  `watchEffect` would retrigger itself because registering reads and writes the
  same registry refs) and owns the document-level keydown (Shift/Alt variants
  pass through; the listener is removed on unmount).
- i18n: `commandPalette.*` in all four locales; command labels reuse
  `toolbar.*`. Sections render session → navigate → tools → skills; the keyboard
  cursor walks the grouped list as one flat index, and a new query resets it.

## Shell Layout: Three Columns (`client/app/pages/home/index.vue`)

The shell is one flex row — left session column, conversation, right sidebar — and each column owns a width band modelled on ZCode's workspace shell. The point of the bands is that no column can be squeezed out of existence by another, and only the columns that are worth less than the chat give way.

| Column | Band | Owner |
| :--- | :--- | :--- |
| Left (`SessionSidebar.vue`) | 280px floor, half the viewport at most, minus what the other columns need; drag the right edge, width persisted | `stores/sidebar-width.ts` (`SIDEBAR_MIN_WIDTH` / `SIDEBAR_MAX_WIDTH_RATIO`) |
| Middle (`NuxtPage`) | `min-width: max(320px, 35%)` — an absolute floor (a message row needs it) plus a proportional one (the chat keeps its share on a large display) | `common/layout.ts` |
| Right (`RightSidebar.vue`) | 280px floor (`RIGHT_SIDEBAR_MIN_WIDTH`), 65% viewport ceiling AND the space left over by the left column plus the conversation's floor (no fixed pixel maximum — the ceiling scales with the window), `shrink` so it gives way when every minimum cannot fit | `stores/right-sidebar.ts` |

- **Both draggable columns clamp against what the layout still needs.** The right column's `clampSidebarWidth(width, viewport, reserved)` takes the left column's width plus `middleMinWidth(viewport)` as `reserved`, so its ceiling is `min(65% viewport, viewport - reserved)` — both ends of every column's band are proportional (left 50% ceiling, conversation 35% floor, right 65% ceiling); without the reserved term a drag on a 1280px window could store 760 and overflow the shell by 80px (280 left + 320 chat + 760 panel), and without a ratio the panel could never grow past 760px on a 4K display. The visible consequence is deliberate: on a 1280px window with the left column at its 280px floor the panel maxes at 552 and the chat sits exactly on its 448px (35%) floor.
- **The clamps compose.** The left column's ceiling is `min(50% viewport, viewport - reserved)`, where `reserved` is the conversation's 320px plus the right column's 280px while it is open (`shellReservedWidth` in `SessionSidebar.vue`). Without that the two fixed minimums would overflow the window on a wide drag. A viewport too narrow for the floor lets the ceiling win: a column wider than the window helps nobody.
- **Narrow-window safety net** (`composables/use-auto-collapse.ts`, thresholds 480 / 360 with a 300ms resize debounce): below a 480px conversation the right column retracts, below 360 the left one does too. It runs once at mount (a layout restored from localStorage can already be too narrow) and then only on WINDOW RESIZE — opening a panel by hand is never undone by the layout.
- **Writability**: the composable writes the two `collapsed` refs, so they must come from `storeToRefs`; a `computed(() => store.collapsed)` throws on write (Vue only warns) and the collapse silently never happens.
- **Not Splitter-based (deliberate).** The conversation and the right column are two flex items, not a PrimeVue `Splitter` pair: when the conversation reaches its 320px floor the RIGHT column starts shrinking, instead of both shrinking proportionally from the start. The layout guarantees minimums, not a ratio. Switching to a fractional split was considered and dropped — the browser/terminal/settings panels host their own resizers, and a second split model on top of them made every nested drag ambiguous.
- **Collapsed is not a width**: the left column's collapsed state stays `w-0` (the parent owns the flag) and expanding returns to the persisted width. The right column keeps its `maximized` mode (`fixed inset-0`), which the `shrink min-w-[280px]` classes must not touch — the class list keeps them in the expanded branch only.
- **The right sidebar's tab strip is an equal-width, proportional-shrink row**
  (`RightSidebar.vue` + `composables/use-tabs-overflow.ts`): every tab is
  `flex-[1_1_9.75rem] min-w-15 max-w-39` — a 156px basis and ceiling, a 60px
  floor — so a tab's width never follows its title (Whiteboard and Browser 2 are the
  same width) and a crowded strip narrows ALL tabs equally before anything
  scrolls. Only when N tabs at their 60px floor no longer fit
  (`N*60 + (N-1)*4 > viewport`) does `overflow-x-auto` take over, with a THIN
  VISIBLE horizontal scrollbar (4px, so the off-screen tabs stay reachable) and
  a gradient fade mask (`tabs-mask-left/right`, anchored to the wrapper so they
  do not scroll with the content) marking the cut-off side. The title fades at its right edge with a `mask-image` instead of an
  ellipsis (the span is the tab's flexible item, so the close button's width is
  already excluded — no per-state offset), and the close X is always in the
  layout but only fully opaque on the ACTIVE tab (idle tabs show it on hover),
  so hovering never shifts the title.

- **Narrow-height panels own one vertical scroll**: `SkillsPanel.vue` keeps the
  flex chain intact (`h-full min-h-0` root → `flex-1 min-h-0` content wrapper →
  split `flex-1 min-h-0` → each column `min-h-0` + `overflow-y-auto`). The root
  scrolls HORIZONTALLY only (`overflow-x-auto overflow-y-hidden`; the 520px
  `min-w` floor), and the old `max-height: 72vh` caps are gone — a viewport-relative
  cap could exceed a short panel and create the second scrollbar.
- **The history skeleton has a 200ms grace** (`use-session-activation.ts`): a
  new session's empty history resolves immediately and must not flash a
  skeleton, so `isHistoryLoading` is armed by a 200ms timer that a fast
  `syncHistory` clears; a slower switch still shows it.
- **Dark theme is neutral**: Aura 4.5's dark `surface` scale carries a warm/red
  tint, so `NoirPreset` overrides `colorScheme.dark.surface` with the Tailwind
  zinc scale and `surface.0 = #0a0a0a`, and `html.dark` sets
  `background-color: #0a0a0a`. The shell and every teleported overlay (Dialog /
  Menu / Popover) therefore share a neutral near-black background.

The toolbar keeps ONE app-wide switch — the theme toggle, immediately left of the Menu button. The interface language lives in the Menu's FIRST entry, System Config, as its LAST tab (Internationalization): the panel is the app-wide settings surface, and a user who cannot read the current UI finds the language before anything else there. The tab is appended last on purpose — the panel's footer / embedder-refresh / dirty-state logic is keyed by tab INDEX, so inserting it anywhere else would silently re-target those rules. Every switch funnels through `useLocaleSwitch` (`setLocale` **plus** the `i18n_redirected` cookie `app.vue` reads at boot — `setLocale` alone switches the session and forgets the choice on reload).

### Left Column: the Navigation Registry (`client/app/stores/nav.ts`)

The left column's body is no longer a `sidebarBody: 'sessions' | 'files'` binary — it is a `NavItem[]` registry (id / icon / labelKey / component / scope, optional `badge()`, `minWidth` and `experimental`), persisted as `activeId`. `SessionSidebar.vue` renders the icon row from `items` and mounts `activeItem.component` inside `<KeepAlive :max="5">`, so a new feature registers its panel instead of editing the store and the shell.

- **`experimental: true` gates the first activation.** The item wears a small amber flask and `SessionSidebar.onNavActivate` opens the shared confirmation dialog (`experimental.title/message/continue/cancel`, four locales) instead of switching panels; "continue" writes `experimental:<id>:dismissed` to localStorage and activates. `meetings` and `superagent` are the current experimental entries (the Superagent console was URL-only before it joined the registry).

- **`component` is optional on purpose.** An item registered before its panel exists renders `components/NotImplementedPanel.vue` (S7: "not yet implemented / coming soon", four locales) instead of an empty column; swapping in the real component is a one-line change that leaves id / icon / label / scope untouched.
- **`chat` and `files` are imported synchronously, the rest stays lazy.** `defineAsyncComponent` never commits a render without a Suspense boundary, so an async default panel leaves the nav body empty under happy-dom; only panels the integration suite does not assert on may stay async.
- **The dynamic component needs `:key="nav.activeId"`.** Without a stable key, switching panels crashes KeepAlive in `parentComponent.ctx.deactivate is not a function`.
- **`ensureSessionCharacter` lives in `pages/home/components/session-character.ts`**, not in `SessionSidebar.vue`: the session-list panel needs it, and importing it back from the shell closes the nav store → panel → shell → nav store cycle that dpdm gates on.
- **Meeting conversations get their own route, `/meeting/:id`**, which `utils/session-route.ts` must keep in `RESERVED_SESSION_SEGMENTS` — otherwise the meeting id in the URL is parsed as a session id and scopes the right sidebar to a session that does not exist.
- **Experts, meetings and the global flow board are UI-only today.** `expert-registry.ts` and `meeting.ts` default to `useMock = true` (the registry/meeting backends are specified in their own plans, not shipped); `taskflow.loadAllFlows()` reads `GET /api/taskflow/flows`. Flipping `useMock` switches the same action surface to `/api/experts` and `/api/meetings[/:id[/messages|interrupt|confirm-end|execute]]`. The mock branches must mutate their arrays in place — calling `loadAll()` after a mock mutation reseeds from the seed constant and silently discards the change.

### Right Sidebar: Panel Groups and Search (`stores/right-sidebar.ts`)

The panel kinds are partitioned into three groups (`PANEL_GROUPS`: `session` / `tools` / `config`) via `groupOfKind()`. The store owns `activeGroup`, `groupTabs` (the active group's tabs, what the strip renders) and `searchPanels(query, t)` (cross-group label search); `openTab()` also switches the group to the opened kind's group, so opening a panel from search or from a toolbar button lands on a strip that contains it. `RightSidebar.vue` keeps optional-chaining fallbacks (`store.groupTabs ?? store.tabsInScope(...)`, `store.searchPanels?.(...)`) so scope-only test doubles still drive the strip.
