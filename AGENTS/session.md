# Session Lifecycle

Part of [AGENTS.md](../AGENTS.md) index.

Queued input, interrupt continuation + message edit, side chats, stream broadcast/reconnect and per-turn log/trajectory identity.

## Queued User Input (`server/service/stream/input_queue.py`)

A message sent while the session is busy is persisted as a `QUEUED` row in
`user_input_queue` (SQLite, `server/queue/user_input_queue.py`; cap =
`INPUT_QUEUE["max_active_per_session"]`, dedup by `client_msg_id`) and answered
by the `queued` WS frame with its FIFO position. The composer says so: while a
turn runs, `inputBox.vue`'s placeholder switches from "Type a message" to
`chatInput.queueHint` ("Keep typing to queue" — four languages in the component's
inline block), and that hint is skipped when the box is disabled (a HITL prompt
takes the input slot; the disabled text wins). The turn runner drains those
rows **one per turn** (`server/service/stream/turn_runner.py::_drain_loop` claims a
single row via `claim_next` and `_execute_single` drives it), so N queued
messages produce N turns and N replies — one answer per user bubble — never one
merged answer. `on_turn_finished` kicks the drain; a HITL-pending session drains
nothing until the resume completion.

Each queued row is manageable from the client (`cancel_queued` / `edit_queued` /
`send_now` frames → `queued_cancelled` / `queued_updated` / `send_now_ack`
`{event, session_id, msg_id, ok}` acks): cancel voids a `QUEUED` row (a
`CLAIMED` one is already inside a turn and is refused), edit rewrites only a
`QUEUED` payload, and `send_now` stamps the row's `priority` to 1 **before**
cancelling the running turn — the cancel-triggered drain then claims the
prioritised row first (`claim_next`'s `ORDER BY priority DESC, created_at ASC`
stays the single ordering rule; the row keeps its real `created_at`).

## Interrupted-Answer Continuation & Message Edit (`server/service/interrupt/resumable.py`)

Two chat-row actions on the SAME per-session agent socket: **Continue generation** (resume an
interrupted pure-text answer) and **Edit message** (rewrite a sent user message and
re-run that turn). Both are additive WS frames; both fail open with one ack.

**Continue.** The cancel / heartbeat-timeout path already heals the checkpoint
and writes an `[interrupted] {partial}` marker (`interrupt_marker.py`). What was
missing was identity: `_record_resumable_breakpoint` (in `server/service/stream/messages.py`)
stores `StateKey.RESUMABLE_BREAKPOINT` — mem + DB dual-write, like the token
budget counters — as `{marker_id, partial_text, reason, at_turn_id, turn_seq,
is_reasoning_only}`, and ONLY when the write was fresh (`wrote_checkpointer`),
`healed_calls == 0` (a dangling tool call needs a rerun/skip decision this MVP
does not make) and the turn produced visible text or reasoning. `turn_seq` is
the human-message count the marker id was derived from — the validation
fingerprint. `StreamDriver` adds an additive `resumable` boolean to `stopped`
(the cancel path and the WS stop ack) and to `done` (a heartbeat timeout ends
the turn NORMALLY, so the button must not need a `stopped` frame).

A new turn clears the breakpoint: `_GenerateTurn.__init__` (all generation turns,
the queue drain, the auto turn) and `_ResumeTurn.__init__` (HITL resume), gated
by the class flag `_clears_resumable_breakpoint` so `_ContinueTurn` keeps it for
itself. The client's `stopped`/`done` handler cannot rely on `streamingTurn` —
the user's own Stop clears it before any frame arrives — so the `ws:resumable`
handler falls back to the transcript's tail row.

`continue_generation` (WS frame) VALIDATES before streaming: no live task
(`busy`), breakpoint present and still the trailing marker with a matching turn
count (`stale`, which also drops it). Then `_ContinueTurn(_GenerateTurn)` runs
with `_is_continuation = True`: `_prepare` re-validates against the live
transcript, CONSUMES the breakpoint (one shot), rewrites the marker to the clean
partial text through `agent/state_port.py::restore_interrupt_marker` (same id →
`add_messages` upsert; refuses an absent id instead of appending) and picks
`_REASONING_ONLY_PROMPT` from `is_reasoning_only`. The rest is the existing
max-tokens continuation: the injected prompt is a `HumanMessage` tagged
`metadata={"internal": True, "provenance": "continuation"}`, and
`message_persistence._is_persistable` filters that provenance so the prompt
never shows up as a user row (this was pre-existing max-tokens behavior too).
A cancelled continuation writes its own breakpoint through the inherited cancel
hooks (the continuation prompt advances `turn_seq`, so the next marker id
differs). The client sends `continue_generation`, reads the ack
(`ok`/`busy`/`stale` → toast + hide + history reload), appends the chunks to the
interrupted row (stripping the marker prefix locally) and lets `done` reload
history — after which the persisted marker row and the continuation row are two
rows (accepted; MesMemory is append-only).

**Edit.** `edit_message {turn_num, new_text, msg_id, row_id?}` is refused while
`detect_state(session_id).busy` (a live turn or a pending approval owns the
transcript). Only the NEWEST user message is editable: the client's pencil
(`canEditMessage`) requires the row to be the last USER-role row in the loaded
transcript (internal carriers such as workspace notices / subagent completions
are `role=human` with a non-`user` origin and neither qualify nor end the
search), and the server refuses anything else with `not_latest`
(`context_engine.store.core.get_max_user_turn_num` = `MAX(turn_num)` over
user-origin human rows). An older edit has no rollback boundary for the turns it
would discard, so the limitation is semantic, not cosmetic.
`context_engine.store.core.find_user_turn_cut` maps the clicked row to
`(ordinal, cut_turn_num)`: `origin = 'user'` human rows only, so the ordinal
matches the checkpoint's human count while `cut_turn_num` is the persisted BATCH
number — they are NOT the same thing (`add_messages` starts a new `turn_num` per
persistence batch, so one user turn spans several numbers).
`agent/state_port.py::truncate_messages_after_turn` then removes that ordinal's
human message and everything after it from the live checkpoint through
`RemoveMessage` (the checkpoint is pruned to latest-only, so history rewind is
not available), counting turns over non-`metadata.internal` humans (reminder
blocks / notices belong to the turn that follows them); `-1` = the turn was
compacted away (`compacted`, never a silent partial truncation). That truncation
runs BEFORE any file is touched: it is the only step that can still refuse, and
a refused edit must not leave the workspace reverted.
`store.core.delete_messages_from_turn` hard-deletes `turn_num >= cut` and
re-points `session_leafs` at the previous turn (first turn → leaf cleared), so
the re-run's batch reuses the edited turn's number. The edited text is then
re-submitted through `submit_user_input` with a FRESH `msg_id` (the old one is
tombstoned by the dedupe) — the normal `turn_started`/`chunk`/`done` flow
follows.

The workspace half is `shadow_git.restore_to_turn` (ZCode-style rewind), run in
that window: the edited turn's FLOOR — the chain tip that preceded its first
snapshot, recorded by `_take_snapshot_locked` and persisted per root in
`projects/<hash>.json` — is checked out wholesale, files CREATED during the turn are
deleted (index-vs-target-tree plus untracked, git's own excludes doing the
filtering), and a `post_restore` snapshot re-anchors the chain to the restored
tree (otherwise the re-run's floor would describe the pre-rollback state and a
later edit could resurrect the removed files). No snapshot this turn → no floor
→ `no_checkpoint`, and the edit proceeds unchanged (`rollback_skipped`). Floors
are process-scoped (a boot id guards against turn-number collisions), so an
edit after a restart never rolls back to an older turn. The client truncates
`chatMessages` at that turn, appends an optimistic user/AI pair with the SAME
turn number, and purges the Dexie cache from that turn on
(`clearCachedMessagesFromTurn`) — without that purge the local cache merge
resurrects the deleted rows on the next history load. Edit mode is entered from
the bubble's pencil (the newest persisted user row only), prefills the composer
(`setDraftText`), shows a banner and routes the composer's send to `handleEdit`;
Esc cancels. Ack contract: failures (`busy` / `not_latest` / `compacted` /
`not_found` / `failed`) settle the page and reload history; a skipped rollback
sends `ok: true, rollback_skipped: true` as a WARNING only — the re-run's
frames still follow.

## Chat Selection Quote & Side Session (`ChatBox.vue` / `SideChatPanel.vue`)

Right-clicking a **valid text selection inside one message row** opens a PrimeVue
`ContextMenu` anchored at the pointer. A right-click with no selection (or on a
control) does NOT call `preventDefault`, so the browser's native copy menu still
works.

- **Guard** — `client/app/composables/use-chat-selection.ts::inspectSelection(root)`
  returns `null` for a collapsed/empty selection, more than
  `MAX_SELECTION_CHARS` (8 000) characters, a selection outside the chat list,
  one starting in `button/input/textarea/select/[contenteditable=true]/
  [role=dialog]/[role=menu]/[data-hitl-card]/.p-contextmenu`, or one whose
  common ancestor has no `[data-message-id]` (a selection spanning two rows).
  `ChatBox` adds `data-message-id` / `data-message-role` to each message row;
  `selection-enabled` is false while a HITL card owns the input (the page passes
  `!hitlRequest`), and `allow-side-chat` is false inside the side panel.
- **Add to current session** — `ChatBox` emits `selection-add`; the page calls
  `inputBox.addQuoteChip(text, sourceLabel)` →
  `use-text-selection.ts::insertQuoteChip` inserts an atomic
  `<span contenteditable="false" class="text-quote-chip" data-quote-text="…">`
  (the label is a 40-char preview). `extractTextForSend` now turns that chip into
  a markdown blockquote (`> line` per line) and never leaks the preview; the
  file-mention branch is unchanged and still extracts `@path`.
- **Ask in a side chat** — the SERVER creates the child
  (`POST /sessions/side_chat`, `server/service/side_chat_service.py`) as a
  COMPLETE FORK of the parent agent (NOT a subagent): its first turn is seeded
  with the parent's checkpoint transcript — including tool/browser results that
  never reached the message store — and the parent's per-session settings
  (main model, thinking, custom mapping, search backend, budget cap, agent
  config, project directory + its announced directory/git baselines, access
  mode) are copied. The copied messages carry
  `additional_kwargs["side_chat_context"]`, which `MessagePersistence` filters,
  so the child's visible history holds only its own new turns. The fork is cut
  at the parent's last completed assistant answer, so a dangling tool call (a
  pending HITL approval or an interrupted run) is never replayed into the
  child. Creation is IDEMPOTENT: an optional `client_request_id` in the POST
  body — the same (parent, key) pair answers the SAME child with
  `deduplicated: true` instead of a second complete fork (the client reuses one
  key per parent for 30 s, so a re-click after a lost response cannot duplicate).
  The link lives in `src/data/side_chats.db` (`fork_mode=1`; older text-
  snapshot links keep the bounded fallback) and the child appears in the normal
  session list as an ordinary session (its visible history still starts empty),
  so a closed panel is recoverable by reopening it. `createSideChatSession`
  (`use-side-chat.ts`) also copies the parent's preset binding and locked
  character snapshot into Dexie, caches the child's placeholder meta and
  announces it via `session:created` (so the list row appears immediately; a
  later list refresh replaces it with the server-derived title), then opens a
  session-scoped `sideChat` right-sidebar tab whose payload carries
  `{sessionId, quote, source, parentSessionId, inherited}`. The
  panel reads that payload on mount (no mitt race) and prefills the quote chip.
  `SideChatPanel.vue` reuses the page's lifecycle / draft-persistence / chunk /
  HITL / chat-stream slices over the child's own persistent socket, history and
  approvals; it has a compact question/plan/generic approval card. The child is
  PARENT-SCOPED, not tab-scoped: closing the right-sidebar tab only detaches its
  socket (`detachSideChatSession`) and leaves the session, its checkpoint, its
  model/thinking settings and its Dexie display caches untouched. Only deleting
  the parent destroys it — the server cascade cancels its turn, closes its
  browser page, purges its subagent subtree and every store (messages,
  checkpoint, queue rows, trajectory, writes, session dir), then drops the link.
  The client lists the parent's children first
  (`GET /sessions/side_chat?parent_session_id=…`) so it also clears the Dexie
  caches of side chats whose panels were already closed. `DELETE
  /sessions/side_chat` remains as an explicit purge route (not called by the
  tab's X), and a boot sweep removes links whose parent is gone. A side chat can
  never parent another side chat. The strip's down-arrow button
  (`RecentClosedTabsMenu.vue`, the LEFTMOST control in the tab-strip row) opens
  a two-tab menu (Current session / Global) of recently closed tabs: closing a tab records
  it in `rightSidebar.recentClosed` (per parent session for side chats, per
  active session for other session tabs, all global tabs for every session;
  persisted). Each session group keeps its newest 10 pages and the global group
  its newest 10; older entries are dropped, and a destroyed session's entries
  are forgotten (single or batch delete), so another session never sees them.
  Restoring a side chat reopens the panel on the SAME child session with its
  history, using `prefillQuote: false` so the original quote chip is not
  inserted again. The **Current session** tab group is PER SESSION: every session-scoped tab
  carries its owning `sessionId`, `setActiveSession` (driven by the shell's route
  watch) shows only that session's tabs and restores its last active one — or no
  tab at all — so switching to a new session never displays the previous
  session's tab; GLOBAL tabs remain shared and stay active across switches.
  `forgetSession` drops a deleted session's tabs and recent entries.
- **i18n** — menu and chip labels are `chat.selection.*` (central locales); the
  side panel's HITL copy mirrors `[sid].vue`'s inline `hitl.*` block.

**Branch (`fork_turn_num`).** A branch is the same fork machinery
with its fork point parameterized. `POST /sessions/side_chat` accepts an
optional `fork_turn_num`; the link table stores it, and an older
`side_chats.db` gains the missing columns on first connect (additive
`ALTER TABLE` guarded by a PRAGMA check — the VERY first release lacked
`client_request_id` too, and a file without it 500'd every side-chat request
with "no such column", live-verified; old rows read NULL = the legacy "last
completed answer" point). `create_side_chat` validates it (int >= 1; a bool is
not a turn) and answers it back, dedupe included. The incoming number is the
clicked AI row's PERSISTED `turn_num`, which is a per-BATCH number — one user
turn spans several batches (user=1, tool=2, answer=3) — while the checkpoint
cut counts USER turns; `create_side_chat` therefore translates it with
`context_engine.store.core.find_user_turn_cut` (the message edit's own helper)
BEFORE storing it, and an unresolvable row (compacted away) degrades to the
legacy cut. Storing the raw batch number silently misses the checkpoint and
falls back to the full text snapshot (live-verified: the child then answered
with the parent's SECOND turn too). `_history_up_to_turn` cuts the parent
checkpoint after turn N's last call-less AI answer, counting NON-internal
`HumanMessage`s —
reminder blocks and workspace notices belong to the turn that follows them, so
the count matches the client's `turn_num`. A turn cut off mid-tool has no safe
answer boundary, so the cut stops BEFORE that turn's work instead of replaying
the parent's dangling tool call; a compacted turn yields an empty cut and falls
back to the bounded text snapshot. `fork_turn_num=None` keeps a quote side chat
byte-for-byte. The UI entry is the AI bubble's Fork button (hover, beside copy;
emits the row's turn number) — unlike a quote side chat it opens no panel: the
page creates the child and `router.push`es to it. It is hidden while a turn
streams (the parent checkpoint must be settled) and inside a child session
(`GET /sessions/side_chat/link` once per session load; the server refuses a side
chat parenting another, so a fork cannot be forked). The client's idempotency
key is scoped per CREATION (`sidechat:<parent>[:fork:<turn>]`, 30 s reuse
window), so forking two turns never collapses into one child. The left sidebar
marks branched rows from ONE bulk read (`GET /sessions/side_chat/links`) and the
branch badge navigates back to the parent; a branch child's visible history
starts empty exactly like a side chat's (the inherited transcript is model-only).

## Log Tracing & the Trajectory Ledger (`server/service/stream/trajectory.py`)

A turn is one greppable unit. `turn_runner.WsTurnExecutor._drive` opens
`turn_scope(turn_id, session_id)` around the whole turn — a
`logger.contextualize` scope (every log line in the turn carries both ids,
including the middleware chain, tool calls, LLM retries and compaction) AND a
contextvar the frame projector reads. The WS resume path opens the same scope
with its own fresh turn id, and `_execute_subagent` rebinds the CHILD's identity
(child session key + its own turn id) so a subagent's lines never carry the
parent's. `logs/logger.py` adds a JSONL twin of the full log
(`logs/output/json/json_*.log`, `serialize=True`) so
`jq 'select(.record.extra.turn_id == "…")'` pulls one turn out.

`trajectory_events` (SQLite, `SESSIONS_DIR/trajectory.db`) is the structured
per-turn timeline for the UI: `ServerStreamTurn._project` hooks the stream's
frame yield sites and upserts `tool_start`/`tool_end` into ONE row per tool call
(deterministic `event_id`, `json_patch` merge: args from the start, result +
duration + error from the end), the turn scope records `turn_start`, the stream's
completion records `turn_end` (total ms + TTFB), and agent-side producers
(Summarization's compaction) reach the ledger through
`runtime.hooks.RECORD_TRAJECTORY_EVENT` (registered at server assembly) —
`agent/**` never imports the server module. `GET /sessions/:session_id/trajectory`
(`server/trigger/http/trajectory.py`) reads a turn back (`turn_id`, `limit` ≤ 500,
`offset`); writes are per-session pruned to `TRAJECTORY["max_turns_per_session"]`.
Everything in the ledger is fail-open: a metrics write never breaks a turn.
PTC's standalone-todolist synthesis reads the same ledger through
`runtime.hooks.READ_TRAJECTORY` (also registered at server assembly), so
`agent/**` stays free of `server/**` imports on the read path too. The
`tool_end` merge never overwrites the `tool_start` `summary` (a batched turn's
end frame can carry a sibling's stale tool name), and discrete non-tool events
get a per-turn `seq` suffix in their `event_id` so guardrail/gate rows in one
turn do not collapse onto one row.

`scripts/trace_bug.py <session_id> [--bug-pattern REGEX] [--limit N] [--json]`
merges the ledger rows, session-filtered JSONL logs (token-boundary session
match), handoff payloads from `subagent_runs` and the shadow-git dirty paths
into one clipped timeline; `--bug-pattern` centers on the first match and
`--json` emits the structured report. Tests: `tests/scripts/test_trace_bug.py`.

The message store now carries the same identity: `messages.turn_id` (additive
`TEXT` column + a partial `(session_id, turn_id)` index) is stamped by
`_persist_batch` from the server-owned `current_turn_id` contextvar through
`runtime.hooks.GET_CURRENT_TURN_ID` (`context_engine` never imports `server`).
Every persist batch of one conversation turn therefore shares the uuid while
keeping its own per-batch `turn_num`; the same values also ride on
`BaseMessage.additional_kwargs["turn_id"] / ["turn_num"]`. A missing hook or an
inactive scope stamps `""`; rows written before the column stay `NULL`. This is
the join key between `messages` and `trajectory_events.turn_id`.

## Stream Broadcast & Reconnect Resume (`runtime/session/ws_push.py`)

Every streamed frame fans out to **all live sockets of the session** at send
time (`runtime/session/ws_push.py::broadcast_to_session`, called by the two
`StreamDriver.send_frame` sites and the ~14 push sites: turn errors, taskflow
progress, todo pushes, web-search fallback, background-terminal exits, subagent
events, heartbeat/cron pseudo-sessions). Process-level work that is NOT
session-scoped uses `broadcast_to_all` instead (every registered socket,
whatever its session; model download progress is its first consumer). The
registry keeps a per-session bag
(`relation_register.session_id_to_websocket_ids`, 1:N, ordered) plus the 1:1
"newest socket" view; a failed send prunes only that socket. **There is no
replay log and no per-client queue**: each frame reaches each socket exactly
once, and a socket that connects mid-turn receives only frames produced after
its registration.

A viewer that drops mid-turn reconnects and makes ONE HTTP request instead of
a WS snapshot frame: `GET /get_history_by_turn_page?...&include_active_turn=1`
returns `{messages, active_turn}` (without the flag the endpoint keeps returning
the plain row array). `messages` carries every turn that completed while the
socket was down, so no answer waits for the current turn to end; `active_turn`
is `active_turn_snapshot()`'s `{text, has_reasoning, seq, turn_id, turn_num}` or
null. While that request is in flight the socket HOLDS every inbound frame
(`AgentSocket.holdFrames`, capped at 1000, oldest dropped); on the response the
client merges history, applies the snapshot to its turn's row (by `turn_id`,
else `turn_num`, else a new AI row), records the watermark and releases the
queue. A held frame is dropped only when its `turn_id` matches the snapshot's
and its `seq <= snapshot.seq`: the watermark is PER-TURN (each `StreamTurn`
restarts `seq` at 1), so a new turn can never be mistaken for old data. Every
stream frame — chunks and the driver's `turn_started` / `done` /
`hitl_request` / `error` / `stopped` — carries `turn_id`; the client routes by
it, and a late `done` of a previous turn does not settle the current one. The
wait is bounded at 10 s: on timeout the response is gated out of the chat merge,
the queue is released without a watermark, and terminal frames or the busy
watchdog settle the turn. Only a send that already received a chunk can be
concluded as ended-while-disconnected; a pre-chunk send is re-sent (deduped by
`msg_id` while ACTIVE, and also against a recently `DELIVERED` row so a replay
that arrives after the turn finished cannot start a duplicate turn) and stays
pending. The old `resume_stream` WS handler and its
`stream_resume` reply are retained as a legacy fallback, but the client no
longer sends that frame. This snapshot + per-turn `seq` pair is Sherry's
stream-recovery anchor: it restores the text tail without replaying any frame,
while committed tool calls stay queryable in the per-turn trajectory ledger
(`GET /sessions/:session_id/trajectory`; hook events and frame projections share
ONE per-turn sequence — the hooks used to write `seq=0`, so every hook event
sorted before the turn's first frame — timestamps carry milliseconds, and a
failed stream records an `error` event before re-raising, because a timeline
that simply stops reads as "still running"). Because the turn keeps running when
its last viewer disconnects (the socket release no longer cancels it), the
reconnect resumes the SAME turn. Inbound frames are also checked against the
socket's registered session (`_frame_session_allowed`) so one session's socket
can never read another's.

The per-turn trajectory ledger also has a UI consumer: `TrajectoryPanel.vue` is
a SESSION-scoped right-sidebar tab (`right-sidebar.ts` kind/scope, opened from a
tool card's history button or `ChatBox.vue::openTrajectory`). It consumes the
existing `GET /sessions/:session_id/trajectory` only — no backend change —
groups rows by `turn_id`, re-sorts each turn by `(ts, seq, event_id)` (rows
can share a `ts` at millisecond precision, so the server order alone is not
total), and caps at two 500-row pages. It renders tool rows
(name/status/duration/args/result) and lifecycle rows (compact / model_retry /
invalid_tool_call / turn_start / turn_end) with a kind badge; search is
filter-style with an n/m counter, folding is two section switches plus
expand/collapse-all, and a turn menu filters one turn. The pure helpers live in
`client/app/composables/use-trajectory.ts`; `fetchTrajectory` is in
`bridge/session.ts`. No polling and no virtual scrolling in v1.

The ledger's SECOND consumer is the agent-activity tab
(`SubagentActivityPanel.vue`, a SESSION-scoped right-sidebar kind opened from a
`TasksButton` row). It shows ONE sub-agent run: a header (status badge, role,
depth, agent id, ticking elapsed), a **Live** tab (`SubagentTrajectory.vue` —
the CHILD session's ledger over the trajectory WS channel, below), a
**Summary** tab (the
run record: status / role / depth / timestamps / outcome / reasons / delivery,
the full task and the result text capped at 4000 chars) and a **Steer** tab
(`POST /subagents/steer` with `new_instructions`, enabled only while the run
still owns a slot — `isRunning`, i.e. RUNNING or INTERRUPTED — and disabled with
an explanation otherwise). The run id rides the TAB PAYLOAD (`{runId}`), so two
runs open as two tabs (the store's dedupe includes `runId`); `activeActivityRunId`
mirrors the tab currently shown and is cleared on unmount. `TasksButton` renders
the session's agents ZCode-directory style (status glyph / role / task summary /
elapsed) plus a collapsed **Ended** slice (outcome + relative time, newest 20);
both lists hand the jump to the page, which opens this tab. The popover's footer
also opens the **session activity overview** (`SessionActivityPanel.vue`, the
same SESSION scope): three collapsible sections — TaskFlow (per-flow progress
bars + a jump to the board), sub-agents (active runs, a row opens its activity
tab) and foreground tools — aggregating the taskflow / subagent / commands
stores.

The **trajectory WS channel** (`server/trigger/ws/trajectory_ws.py`) makes the
live view event-driven: it registers the `runtime.hooks.TRAJECTORY_EVENT_PUSH`
hook and `TrajectoryStore.append` resolves it after each successful upsert (the
clipped payload is re-parsed; an oversized one rides as `{"truncated": true}`),
fanning the row out to the sockets subscribed under that session id — each
socket routes by `?session_id=` (Robyn's WS adapter has no path params) through
the shared `WSPushChannel`, which gained an optional routing key while the
existing global channels keep `key=None`. The ready frame carries the newest
100-event snapshot as gap-fill (the factory runs AFTER subscribing, so nothing
slips between snapshot and subscription), and the client
(`composables/use-trajectory-stream.ts`) merges by `event_id`: a tool call's
`tool_start` and `tool_end` share the upsert key, so the end's
result/duration folds into the start's args while the FIRST seq/ts wins
(mirroring the ledger's `ON CONFLICT`). A dropped socket reconnects after 2 s
and the new ready frame gap-fills. The main session's `TrajectoryPanel` is
still HTTP-on-demand (a deliberate follow-up, not an oversight).
