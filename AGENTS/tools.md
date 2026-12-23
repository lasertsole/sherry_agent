# Tools

Part of [AGENTS.md](../AGENTS.md) index.

The model-facing tool surface: web search/fetch, browser, MCP, media pipeline, code intelligence, background commands and the skill index.

## MCP Servers (`agent/tools/mcp_plugin.py`)

MCP servers come from TWO layers merged by name (user overrides bundled):
the read-only bundled defaults (`plugins/mcp_server/config.json`, shipped in
the installer) and the user drop folder `APP_HOME/mcp_servers/` — the ONE
writable place a user adds MCP servers in a unified install (`plugins/` is
read-only there; the folder is seeded with a README on first boot of a
desktop home, never in a checkout). Two drop shapes are scanned: a flat
`<name>.json` (the file IS the server spec) and a self-contained
`<name>/config.json` directory whose `$here/` resolves to the directory
itself, so `server.py` travels beside its config; the bundled file's
`$here/` keeps resolving to `plugins/mcp_server/` (legacy behavior). Every
entry parses in ISOLATION — a bad JSON file shows as a ⚠ entry in
`GET /mcp/servers` (`server/service/mcp_service.py`, the extend panel's MCP
tab renders it) and is skipped by the loader instead of failing the load;
noise (non-JSON files, directories without a config) never appears.
`build_mcp_tools()` connects one `MultiServerMCPClient` PER server, so a
dead server costs only its own tools, and the tool names
(`mcp__<server>__<tool>`) still file under the catalog's `mcp` group
unchanged. A config change takes effect on the next backend restart (the
agent graph holds the tool list; the extend panel's restart button rides
the same `restart_backend` command the CUDA pack uses). Only drop trusted
MCP servers — their commands run on this machine.

## Background Commands: Command-Level Cancel (`agent/tools/terminal/bg_registry.py`)

`terminal(run_in_background=True)` starts a child that OUTLIVES the turn, so stopping it cannot go through the turn's cancel: the WS `stop` frame cancels the turn's own asyncio task, and the background child is a separate process group with its own watcher. This feature is the missing verb — stop ONE command, leave the turn and the session's other commands alone.

- `BackgroundTaskRegistry.kill_task(task_id, session_id=None)` reuses `kill_session_tasks`' tree kill (the process group recorded at spawn, SIGTERM → bounded SIGKILL) scoped to one id. It refuses (returns False, signals nothing) for an unknown id, another session's task (the id IS the ownership boundary), and one whose process already exited. `kill_session_tasks` (session deletion) is unchanged.
- The watcher keeps the story straight: after `proc.wait()` a task whose status is already `killed` only records `exit_code` (a killed process exits non-zero, and rewriting that as `failed` would make the panel flicker killed → failed); the exit frame carries `status` + `reason` (`killed` / `exited`). The auto-turn content is ZCode's `<task-notification>` XML, built by `_build_task_notification` with `_normalize_status` (`killed`/`cancelled`/`timed_out`/`stopped` → `<status>killed</status>`, `completed`, everything else `failed`): `<task-id>`, `<output-file>` when a log exists, `<status>`, and `<summary>` — `Background command "<cmd>" was stopped`, `… completed (exit code N)`, or `… failed with exit code N`. There is NO restart instruction or restart tool; whether the agent asks to restart is emergent model behaviour (ZCode parity).
- Two entry points, one method: the agent's `terminal_bg(action="kill", task_id=...)` (main-agent-only, like the other actions) and the UI's `terminal_bg_kill` WS frame, which answers `terminal_bg_kill_ack {ok, task_id, reason}` and lets the watcher's `terminal_bg_exit` confirm the final state.
- Live updates: `_run_background` pushes `terminal_bg_started` after registering the task, so an open popover adds the row without polling; `GET /terminal/bg?session_id=` is the snapshot for mount / reconnect (the registry is process-level and NOT persisted — after a restart an empty list is correct, not lost work).
- The display lives in the toolbar's terminal entry — the third icon above the input box (`TasksButton.vue`), whose popover already lists running sub-agents and foreground tool calls; its third section is `BackgroundCommandsSection.vue` (command / status chip, pid in the row tooltip, Stop on each row), rendered only while the session has commands STILL RUNNING — a settled command leaves the FRONTEND list (its notification is the chat's background card, its log stays on the backend and its record stays readable through `terminal_bg`), and the header counts the running ones only. Nothing about background commands is persisted client-side: the composable is in-memory (snapshot + frames), and no Dexie table holds them. The entry's badge counts sub-agents + foreground calls + running background commands, so a lone detached command is still visible. `use-background-tasks.ts` owns the state (snapshot + the three frames) and `index/[sid].vue` passes it down, so the section is a pure view. It used to be a collapsible strip under the message list; that slot is now free for the chat.
- Freshness is the SNAPSHOT's job, not one frame's: `terminal_bg_exit` is a best-effort session broadcast and is silently dropped when no socket is registered for the session (verified live 2026-10-30: a command killed between turns stayed "running"), so the popover re-pulls `GET /terminal/bg` every time it OPENS (a cache-busted `_=<ms>` param — a snapshot is state, never a cacheable document) and the page re-pulls once ~1.2 s after a kill click. A requested stop renders its own chip (`backgroundTasks.statusStopping`, amber) instead of a stale "running", and `applySnapshot` drops ids that are no longer running from the in-flight stop set, so the row can never claim a stop is still pending after the snapshot settled it.

## Web Search Backends (`agent/tools/web/web_search.py`)

`web(action="search", query=…)` is ONE model-facing action over two
interchangeable providers. The internal Tavily handler pins `name = "web_search"`
(TavilySearch's own default would ship the swap as a second handler name), while
the model always sees the merged `web` tool whatever serves a call. Which one
serves a call is resolved per call
(`resolve_preferred_backend`): the session's explicit choice
(`StateKey.SEARCH_BACKEND`, written by the Model Network panel through
`PUT /sessions/search_backend` and parked/promoted at the turn boundary like the
thinking and model controls) → else `WEB_SEARCH_CONFIG["default_backend"]` →
else availability (a default whose provider is unconfigured switches to the
other one; an explicit choice counts only while its provider IS configured, so a
session pinned to a backend that lost its `.network` entry cannot end up aiming at
nothing). Both unconfigured leaves the tool a stub whose result names the fix.
Tavily keeps its bounded retry and then falls back to SearXNG when an instance
is configured — the one thing SearXNG never does is fall back to Tavily (a
self-hosted deployment may have no key at all, and the pair must not ping-pong).

The fallback is announced, not silent: `agent/tools/web/web_search_push.py` pushes
the best-effort `search_backend_fallback` frame
(`{from, backend, reason, message}`, reason ∈ `tavily_auth_failed` /
`tavily_timeout` / `tavily_error`; an auth failure skips the retries) to the
session's websocket, exactly like the TaskFlow progress push. `client/app/stores/web-search.ts`
turns it into a Notifications entry (source `web_search`, reasons localized from the
CODE at push time through `resolveRuntimeT`, whose `t` takes named params) and
the bell's unread badge lights up — the listener lives in the app shell
(`pages/home/index.vue`), because the frame arrives while a TURN runs and the
user may be looking at another session. The turn it belongs to keeps streaming,
and the result text names its own backend ("SearXNG search results …"), so a
client that misses the frame still shows the truth.

SearXNG lives in `agent/tools/web/web_search_searxng.py`: the instance's JSON API
(`GET {SEARXNG_URL}/search?q=…&format=json&pageno=1`), results ranked by score
and formatted like Tavily's, plus the three connection options a self-hosted
deployment needs — an httpx proxy, engine/category passthrough, and a
TLS-verification toggle for MITM proxies. It NEVER raises: every failure returns a readable line
naming the status and whether the request went `via proxy …` or over a `direct
connection`. `SEARXNG_URL` / `SEARXNG_PROXY` / `SEARXNG_ENGINES` /
`SEARXNG_CATEGORIES` / `SEARXNG_VERIFY_TLS` live in the gitignored `.network`, and
so does `TAVILY_API_KEY`: the Model Network tab is their ONLY editing surface
(`SERVER_HTTP["env_panel_hidden_prefixes"]` withholds `TAVILY_`/`SEARXNG_` from
`GET /env` AND `GET /network-config`, so the Model Config tab — `config.tabs.env`,
renamed from Environment Config — never shows a second, drift-prone editor; writes go
through `PUT /network-config`, reads through the state payload's `env` block,
and the Tavily VALUE never leaves the server). They are read at BOOT, so the panel's save says so — while the
per-session radio applies at once.
`GET /sessions/search_backend` answers the panel's read model (choice, effective
backend, `pending`, both providers' availability and SearXNG's status) and
tolerates an EMPTY `session_id`, because the panel is a settings tab that opens
without a session too. `scripts/dev/mock_searxng.py` implements exactly the call
the provider makes, for exercising the fallback end-to-end without a real
instance (and without a Tavily key: point `SEARXNG_URL` at it and set
`TAVILY_API_KEY` to a dummy to watch the downgrade fire).

The merged `web` dispatcher invokes synchronous handlers through `ainvoke` —
LangChain 1.3's `_arun` requires a keyword-only `config`, so the unavailable
backend's configuration hint crashed instead of returning.

## GraphRAG Query Paths (`skills/builtin/core/multimodal_rag/scripts/graph_rag/path_search.py`)

The vendored LightRAG retrieves entities/relations by vector similarity and leaves
multi-hop joins to the LLM, so a bridge entity outside top-k makes a relationship
question unanswerable by traversal. `path_search.py` adds the explicit layer
(the vendored tree only gains a dispatch hook in `operate.py`):

- **Endpoint resolution** — exact graph node name → graph-label containment
  (`Kepler-7 launch pad` → `Kepler-7 Launch Pad`) → entity-vector recall keyed by
  `compute_mdhash_id(name, prefix="ent-")` (the vdb keys are hashes, not names —
  a raw-name `get_vectors_by_ids` silently returns nothing).
- **BFS** — all simple paths up to `GRAPH_RAG_PATH["max_depth"] = 3`, ordered by
  `(hops, -average edge weight)`, capped at `top_k_paths = 10`, with a
  `max_visit_nodes` budget and a `max_frontier` per-layer cap; a path never
  repeats a node.
- **Beam fallback** — only when BFS finds nothing: bidirectional,
  embedding-guided, `beam_width = 5`, `beam_max_hops = 5`, score =
  cosine(neighbour, opposite endpoint) + `beam_edge_weight × edge weight`.
- **Modes** — `mode="path"` searches paths exclusively and falls back to
  `hybrid` recall when none exists (never an empty context); `mix`/`hybrid`
  queries that read as relationship-shaped (four-language patterns,
  `is_relationship_query`) auto-merge a path section. Both add the chain +
  node/edge descriptions + the traversed edges' source chunks to the prompt and
  the structured raw data (`path_info` metadata). Tunables live in
  `config/features/agent_side/graph_rag_path.py::GRAPH_RAG_PATH`.
- **Env defaults belong in `graph_rag/__init__.py`**, before the vendored import:
  `QueryParam` and the LightRAG dataclass read `TOP_K` / `CHUNK_TOP_K` /
  `COSINE_THRESHOLD` / `MIN_RERANK_SCORE` (tuned to 20 / 12 / 0.4 / 0.5) and the
  graph caps into class-level defaults at import time; setting them in `base.py`
  after its own LightRAG import never took effect.
- **Sparse recall is blocked**: `models/embed_model/text/core.py::CustomEmbedding`
  is dense-only (llama.cpp `create_embedding` / a remote `/embeddings`), the vdb
  is one HNSW cosine index, and `EmbeddingFunc` returns one `ndarray`; BGE-M3
  sparse would need FlagEmbedding/PyTorch or a sparse endpoint. FTS5/BM25 remains
  the documented future option for rare ID/version strings.
- **Embedding is optional at the consumer boundary**: `try_build_embed_model()`
  returns `None` on missing config with the reason in `last_embed_error()`;
  RAG fails fast with `EmbeddingUnavailableError`, context-engine skips semantic
  indexing, and eval drops embedding-dependent metrics. `build_embed_model()`
  itself stays strict.
- **Measurement**: `evals/graph_rag/multihop_bench.py` (20 docs, 102 nodes / 106
  edges, 6 questions, deterministic bridge-token scoring) reports bridge recall
  and context size per mode; `evals/graph_rag/suite.py` stays the single-hop RAGAS
  regression gate. Measured after the change: bridge answer recall 0.875 → 1.000,
  total context −44% (`mix`) / −85% (`path`), path latency 2-13 ms.

## Media Pipeline: Compression, Native Reads, History Budget, Artifacts & Image Generation

Every image the agent sends passes one compression cascade
(`pub/func/media/image_compress.py::prepare_for_model`, aligned with ZCode's
`prepareForModel`/`SQ`). The gate is per image: the longest edge must fit
`image_compress_max_dimension` (2000 px), the raw payload must fit
`max_base64_bytes * 3 / 4` (5 MiB base64 → 3.75 MiB raw), and the estimated
tokens — `ceil(ceil(raw_len/3)*4 * 0.125)` — must fit
`image_compress_max_tokens` (25 000). This is a SENDING gate, NOT the
context-window estimator: `pub/func/estimate_tokens.py` keeps its fixed 85-token
placeholder per image and `ContextLimitGuard` keeps using the provider-reported
`usage_metadata.input_tokens`. The cascade tries WebP passthrough when it
already fits, then a format-preserving re-encode (PNG optimize; JPEG quality
80 → 60 → 40 → 20), a resize to the max edge, 75/50/25% downscale steps, and a
hard JPEG-q20 ladder at 1000 → 200 px; when nothing fits it raises
`ImageTooLargeError` and the caller falls back to its text/skill path. Three
sites use it: `server/service/stream/messages.py::_get_content_list` (WS/Tauri sends),
`agent/middlewares/media_pipeline/tool_media.py::_image_block` (tool
screenshots), and `server/trigger/http/image.py::upload_image` (browser-mode HTTP
upload). The `image_to_text` skill downloads remote images through `safe_fetch`
(SSRF guard, DNS pinning, per-hop redirect re-check and a 50 MiB cap) and hands
the file to its own ITTT model; the old `pub/func/media/image.py` download and
base64 helpers had no live caller and were removed — their bare
`requests.get`/`requests.head` path was an SSRF surface. `is_url` is a shape
check only and must never gate a fetch. `image_compress_enabled` turns
the cascade off for byte-exact passthrough.

`read_file` reads media natively instead of handing the model mojibake or a
skill detour:

- **Images** (`.png/.jpg/.jpeg/.gif/.webp/.bmp/.tiff/.tif`) go through the
  cascade, are written to `TEMP_DIR/read_images/<sha256[:16]><ext>` (the skill path's
  input), and are returned as `[text, image_url]` through
  `native_image_content`. The text names the original path and the compressed
  dimensions; a model without vision gets the text plus an `image_to_text`
  instruction. `read_image_max_bytes` (20 MiB) bounds the file before decoding.
- **PDFs** take one of two paths. A model whose declared capability carries
  `pdf` and a request WITHOUT a page range gets the raw document as a native
  block (`document` for Anthropic, `file` for OpenAI-compatible providers). A
  page range (or a PDF-less model with vision) renders pages through
  `agent/tools/pub_base/pdf_render.py` — PyMuPDF when installed, else poppler's
  `pdftoppm`, 100 DPI, `pdf_render_timeout_s` (120 s), at most
  `pdf_max_pages_per_request` (20) pages, each compressed and attached as an
  `image_url` block. Neither renderer installed reports
  `pdf_render_unavailable`; a supported-PDF model without vision that asks for
  a page range gets `pdf_pages_images_unsupported`; a model with neither family
  gets `pdf_not_supported`; `pdf_max_file_bytes` is 20 MiB.
- `ContextEviction`'s `read_file` slicer leaves a BLOCK-LIST result untouched:
  its text is already budgeted by the tool, and slicing `str(content)` would
  embed the whole base64 payload and cut the media block away.

History media is projected against a byte budget at REQUEST time — there is no
checkpoint rewrite and no unconditional strip. The capability scrub
(`scrub_messages`: unsupported families become text placeholders) stays in
`MultimodalProcessor.wrap_model_call` and runs first; the budget half is the
separate `MediaBudgetProjectionMiddleware`
(`agent/middlewares/media_pipeline/budget_projection.py`, registered in BOTH the
main and child chains, so a subagent reading many images is budgeted too). It
keeps every `image_url` / `audio_url` / `video_url` block that fits
`history_media_budget_bytes` (75 MiB, ZCode's `Mui`) choosing newest-first by
message index. The latest real user message's media is PROTECTED
(`preserve_latest_user_media`, resolved through `is_user_message`; a transcript
without `metadata.origin == "user"` falls back to the newest media-bearing
HumanMessage) and is kept even over budget. Only inline data-URL payloads are
measured (decoded size; a remote URL is fetched by the provider and costs zero),
and a dropped block becomes
`[Attached image]\n[Media omitted from provider request … media budget.]` in a
`model_copy` request copy. A session under budget therefore keeps all its
images; the old `_strip_history_images` (which dropped history media after every
text turn) is gone.

Uploaded images are persisted in a content-addressed artifact store
(`agent/tools/pub_base/artifact_store.py`): SHA-256 prefix (16 hex) + media
family + extension, under `SRC_DIR/<session_id>/artifacts/`, written once
(existence dedupe under one process lock) and referenced as
`sherry-artifact://<session_id>/<name>`. `ImageUrlHandler` stores the original
compressed bytes there and puts the URI in `additional_kwargs["images"]` (the
temp copy stays timestamped because the skill path and the temp sweeper expect
it); `GET /artifacts/:session_id/:name` serves it (`server/trigger/http/artifacts.py`,
session-scoped — another session's name is a 404), and the client resolves the
URI through `/artifacts` in `use-chat-media.ts` and in markdown answers
(`ChatBox.vue` runs the answer through `resolveArtifactRefsInMarkdown` before
markdown rendering).
`media_offload` reuses an existing artifact (`find_artifact` by content hash)
instead of decoding and writing a second copy at compression time.
`artifact_store_enabled` (default true) off restores the legacy timestamped
`media/<ts><ext>` copy and the `/media` URL; artifact URIs written earlier stay
readable.

**Image generation** is the reverse direction over the same store.
`agent/tools/image_gen.py::ImageGenerationTool` (`image_generation`, main-agent
only — registered by `build_image_gen_tool`, which returns `[]` unless the
`TTI_*` family names both a model and a key) calls
`models/TTI_model/core.py::TTIModel.generate`. The provider half sends the
OpenAI-compatible Images API request: `model`/`prompt`/`n`/`size` always,
`quality` only when applicable (a legacy `standard`/`hd` is dropped for a
gpt-image model), `response_format="b64_json"` forced for `dall-e-*` and
omitted for `gpt-image-*`/`chatgpt-image-latest`, and the newer-only
`background`/`output_format`/`output_compression`/`moderation` plus DALL·E
`style` routed to the model family that accepts them. A URL response is
downloaded with a 50 MiB cap. `n` is clamped twice — per model
(`IMAGE_GEN_MAX_OUTPUT`: `dall-e-3` 1, `dall-e-2` and gpt-image 10, unknown 1)
and `IMAGE_GEN["max_n"]` (10). Each returned image is persisted with
`write_artifact(..., media_type="image")` (same SHA-256 dedupe and
`sherry-artifact://` namespace as uploads) and the tool answers Markdown
`![generated image N](sherry-artifact://…)` lines the existing gallery/lightbox
renders; a provider/configuration/artifact failure comes back as `Error: …`
text. The provider call runs in `asyncio.to_thread`. Phase 1 is generation only
(`inputImageMask`/inpainting and partial-image streaming are not wired), the
`TTI_*` keys live in `.models` (already present in 模型配置), and the
input-media capability catalog is deliberately NOT extended — output-model
limits live in `IMAGE_GEN_MAX_OUTPUT`.

The same provider backs the `text_to_image` skill's terminal-run script
(`skills/builtin/text_to_image/scripts/core.py`). The terminal tool injects
`SHERRY_SESSION_ID` into every child environment (sync, async and background
spawns — `_child_env`), the script generates through `TTIModel`, stores each
image with `write_artifact`, PRINTS every URI to stdout and reports failures as
`[error] …`; the previous script printed nothing and saved under
`STATIC_DIR/images`, so the agent never learned where the image went.

Tool results render through the same artifact store: `ChatToolCard` extracts
`sherry-artifact://` references from ANY tool result and shows an
`ArtifactImageGallery` thumbnail grid in place of the plain `<pre>` (the
collapsed card shows it too, so a generated picture cannot hide behind the
fold), clicking opens the shared `useImagePreview` gallery, and a collapsed
TURN (`use-chat-turn-fold.ts::classifyTurnFold` → `ChatTurnHistoryStatus`)
peeks up to four of the hidden tool rows' thumbnails beside its expand trigger.
The skill's plain URI lines and the tool's markdown references ride the same
branch.

The end-to-end surface is `tests/agent/middlewares/test_media_pipeline_e2e.py`:
a scripted stub model drives the real `create_agent` graph through server
compression → the artifact store and `GET /artifacts` → `read_file` image/PDF
blocks → the history budget (fit, then a zero-budget drop), with no network.

Chunked media upload (ZCode parity) is the browser/Tauri transport for
attachments over one POST's practical size. `bridge/upload-chunked.ts` opens a
session with `POST /upload/begin?session_id&filename&content_type&total_chunks&total_bytes`,
then posts every chunk as `POST /upload/chunk?upload_id&chunk_index` and finishes
with `POST /upload/complete?upload_id`; a single-chunk payload keeps the
whole-body `/images|/audio|/video/upload` route. Chunks for ONE file are sent
strictly in order — the server (`server/trigger/http/upload_chunked.py`) rejects
a gap (`code=chunkGap`) or a replay (`code=chunkConflict`), so file-level
parallelism lives in `uploadMultipleFiles`/`runPool` (up to
`max_concurrent_files`, 8 lanes), never inside one file. `GET /upload/status`
returns the contiguous received count for `resumeUpload`; `POST /upload/abort`
discards the staging directory. Staging lives in
`TEMP_DIR/upload_chunks/<upload_id>/` with a `meta.json` (session, filename,
content type, totals); `begin` validates the declared size against the per-kind
cap and the chunk count against `ceil(total_bytes/chunk_size)`, `complete`
concatenates, hashes, and writes `<sha256[:16]><ext>` into the SAME per-kind
directory the whole-body route uses — identical bytes reuse one file and URL.
`bridge/upload-cache.ts` hashes each payload with SHA-256 and keeps a 30 s Dexie
`uploadCache` row (`schema v7`, including the live `upload_id`/status so a
refresh can resume), so sending the same bytes twice reuses the first URL;
caching is fail-open. The socket passes the real session id to
`uploadRequestMedia`, which decodes each base64 entry and routes the whole list
through `uploadMultipleWithCache`; `uploadBase64ToUrls` remains the whole-body
fallback.

Markdown images are a gallery: after sanitization `safeHtml.ts::markMarkdownImages`
marks every `img` outside a link/button (class `markdown-image`, `data-act="image"`,
`role=button`, `tabindex=0`, aria label, loading/error classes), and the
delegated click/keyboard handler collects the `img.markdown-image` elements in
the same `[data-message-id]` bubble and calls
`useImagePreview.openGallery(items, startIndex)`. The existing
`ImagePreviewOverlay` now renders previous/next buttons, ArrowLeft/Right,
a `current / total` counter, and cycles its tab stops; `openPreview(src)` stays
for single-image consumers (attachment thumbnails, Mermaid figures). Loading
images carry `.markdown-image-loading` (shimmer in `assets/css/main.css`), a
broken one gets `.markdown-image-error`. Alt text/`src` are untouched.

## Multimodal Capability Catalog (`config/model_capabilities.py`)

The media pipeline's auto mode resolves each media family through one cache
(`agent/middlewares/llm_capability_cache.py`) in this order: the tracked
`config/model_capabilities.json` catalog (overlaid by the `model_capabilities`
object in `sherry.jsonc`) → the learned labels in
`src/data/model_capabilities_runtime.json` → `"auto"`. A DECLARED model is
answered without probing (and `set_capability` refuses to override a
declaration; the user override is the correction path); an undeclared model is
probed once and its `supported`/`unsupported` result is persisted. The
success path of a native call writes `supported` for still-`auto` families
(silent blindness still writes `unsupported`). `pdf` is a first-class family
(`document` / `file` blocks, no skill fallback): an unsupported PDF is scrubbed
to a text placeholder telling the user to supply images or text. The catalog is
shipped via `packaging/build_backend.py`'s DATA list; editing the JSON changes
the routing without a code change.

## URL Fetching (`agent/tools/web/web_fetch.py`)

`web(action="fetch", url=…)` reads ONE http(s) URL and hands it back as markdown
— the companion to the `search` action (search finds URLs, fetch reads one).
The internal handler remains `web_fetch`; the model sees only `web`. Two branches:

- **public** (default): `is_public_url` (its own DNS resolution) then
  `safe_fetch` — the same SSRF guard + DNS pinning + per-hop redirect re-check
  the media pipeline uses; the body is capped at
  `TOOLS_TIMEOUTS["web_fetch_max_bytes"]` (10 MiB) and the fetch at
  `web_fetch_timeout_seconds` (30 s);
- **local / private** (`localhost`, literal private / loopback / link-local
  IPs): REFUSED unless `SHERRY_WEB_FETCH_ALLOW_LOCAL=1` (tracked `.env`,
  default 0, read per call). Then httpx does the fetch (`verify=False` — dev
  servers and self-signed certs — with a 5-hop redirect cap and a 10 s budget).
  Address classification is literal-only: a public hostname resolving to
  127.0.0.1 still goes down the public branch and is refused there, so the
  switch can never turn a public-looking name into a local fetch. This is the
  deliberate escape hatch for debugging a dev server the agent is running; the
  switch reaches every service this machine can see.

Both branches share the tail: a non-HTML body (JSON, plain text) is returned
VERBATIM (html2text would escape and reflow it), HTML goes through `html2text`
(scripts/styles/noscript stripped first; a tag-stripping fallback if the import
ever fails), and the output is capped at
`TOOLS_TIMEOUTS["web_fetch_max_output_chars"]` (50 K chars) — the context
eviction layer is the second net for whatever still arrives oversized. The tool
is in the `web` catalogue group with `idempotent: False`; it is not
`main_only`, but a specialized child receives it only through the merged `web`
name on the `explore` allow-list. Tests:
`tests/agent/tools/test_web_fetch.py` (handler) and
`tests/agent/tools/test_web_tools.py` (merged surface).

## Agent-Controllable Browser (`config/features/infra_side/browser_agent.py`)

Opt-in and OFF by default (`SHERRY_BROWSER_AGENT_ENABLED=1` + restart; the
「Model Config」 panel grows a `SHERRY_BROWSER` group for its switches (they live in
`.network`)). With the feature off no browser tool is registered, every
`/browser/*` route answers 404 and no Chromium is ever spawned.

**Server side** — `server/service/browser_manager/cdp.py` is a thin CDP transport (one
WebSocket, JSON-RPC ids, flat sessions, _droppable_ screencast events) plus the
launcher: it probes `--no-sandbox` last (the first attempt is capped at 6 s so a
host without user namespaces pays seconds, not the whole launch budget) and
honours `SHERRY_BROWSER_HEADLESS` (default: headed when a DISPLAY exists). The
process singleton `browser_manager/` (the split package; the concrete class lives in `_manager.py`) keeps pages per session, stores snapshot
refs SERVER-side (cleared on navigation), bounds every verb (timeouts, element /
text / screenshot caps), evicts the LRU past `max_pages`, reclaims pages unused
for `idle_timeout_s` unless a panel is watching them, and reaps its Chromium on
exit (`shutdown_browser_blocking` signals the exact PID). The debug port never
leaves the process: `status()` reports the page count, never the port, and the
devtools frontend is built in-process.

**Routes** — `GET /browser/status`, `POST /browser/page|navigate|close` (the
panel's HTTP face) and the live channel `/browser/ws` (gateway token + login
ticket): screencast frames out, `nav`/`reload`/`back`/`forward`/`viewport`/
`input`/`watch`/`devtools` in. A user-initiated navigation reaches the address
bar through `Page.frameNavigated` (a `chrome-error://` page keeps the URL the
user asked for); the screencast stops when nobody watches a page.

**Agent side** — the merged `browser` tool (action =
navigate / snapshot / click / type / press / scroll / screenshot / console /
network / hover / select / check / drag / upload / wait / get / check_state) lives in the
`browser` catalogue group, is MAIN-AGENT-ONLY (`metadata["scope"] =
"main_only"` — the subagent tool policy drops it unconditionally), and is taught
by the `browser` playbook skill (`skills/builtin/core/browser/SKILL.md`,
scriptless, hidden from the index while the feature is off). The seventeen verbs
are thin handlers over the same manager; the original `browser_*` classes remain
internal handlers and are exposed only by `build_legacy_browser_tools()` for
tests. The element verbs share one contract: the snapshot's ref resolves to its
server-side LOCATOR (a ``{tag, index, descend}`` chain, one step per root hop —
not an xpath, which cannot cross a shadow boundary or a frame), one
`Runtime.evaluate` round trip performs the action or reads the property, and the
failures are the same readable "take a fresh snapshot" refusal. The snapshot
walk PIERCES open shadow roots and same-origin iframes (a component library's
real controls live there), and the coordinate verbs add each frame's offset so
hover/drag land on the right pixel; a CROSS-ORIGIN frame's `contentDocument` is
null, so its content stays outside the snapshot — the documented boundary.
Legacy string refs (an xpath) are still accepted by the resolver. `drag` additionally dispatches real
mousePressed/mouseMoved/mouseReleased events between the two refs' centres (a
pointer drag; an HTML5 dragstart/drop handler may not fire), and `upload`
resolves the element to an `objectId` and calls `DOM.setFileInputFiles` (at most
20 files; every path must exist INSIDE the session's project directory, its
session directory or `TEMP_DIR` — an upload sends file content to a page, so an
arbitrary path would be an exfiltration channel the path gates never see).
`wait` polls every 100 ms against
`wait_default_timeout_s` (5 s default, capped at 120), and `get` /
`check_state` read text / html / value / attribute / rect and the boolean state
(visible, hidden, enabled, disabled, checked, unchecked, editable, focused).
With `SHERRY_BROWSER_AUTO_SCREENSHOT=1` a page-changing verb's successful text
result becomes `[text, image_block]` — the capture is bounded by
`auto_screenshot_max_bytes` (512 KiB) and any failure is silent (the verb's own
text is the answer); the switch is off by default.

**Passive debug capture** — controlled live by the App Config key
`browser.debug_capture` (系统配置 → 应用配置; `SHERRY_BROWSER_DEBUG_CAPTURE`
overrides it for one launch), every ordinary page enables `Runtime.enable` /
`Network.enable` / `Log.enable` through `_BrowserDebugCaptureMixin`.
`Runtime.consoleAPICalled`, `Runtime.exceptionThrown` (text + up to 10 stack
frames) and `Log.entryAdded` land in per-page ring buffers
(`debug_buffer_max`, 200); `Network.responseReceived` keeps only status >= 400
and `Network.loadingFailed` resolves its URL through the `requestWillBeSent`
map — headers, cookies and bodies are never read. WebSockets are captured as
ONE row per connection (`webSocketCreated`, mutated by
`webSocketHandshakeResponseReceived` / `webSocketFrameSent` /
`webSocketFrameReceived` / `webSocketFrameError` / `webSocketClosed`): the row
carries the handshake status, lifecycle phase and frame COUNTS — frame payloads
are never read, matching the no-headers/no-bodies rule. A main-frame
`Page.frameNavigated` and every explicit navigate / history move clear the
buffers. `browser(action="console")` reads console output plus uncaught
exceptions (level filter, optional exceptions), `browser(action="network")`
reads failed requests and WebSockets (`min_status`, `include_failures`,
`include_websockets`); with the switch off both answer a disabled notice
instead of pretending the page was quiet.

Since the 2026-11-09 audit (H5) navigation and reads reuse the
`web(fetch)` SSRF verdict: `agent/tools/browser/tools/_shared.py::validate_navigation_url`
allows http(s) only, refuses local/private/metadata targets unless
`SHERRY_BROWSER_ALLOW_LOCAL=1`, and resolves public names through
`is_public_url`; the final URL after a redirect is re-checked, and
snapshot/screenshot/evaluate/get re-check the page's ACTUAL URL before returning
content — a blocked page is parked at `about:blank` and the result is withheld.
`browser(action="screenshot")` writes a PNG and
returns **the image itself** when the serving model reads images natively
(`media_pipeline/tool_media.py::native_image_content` — the `image_to_text`
skill is the fallback for a model without vision, never the route a
vision-capable one takes; the per-request capability scrub and the retry
fallback strip the block again for a model that turns out blind, and the
request-time history media budget drops it only once the session's retained
images exceed the byte budget); `browser_evaluate` stays a separate tool and registers only
with `SHERRY_BROWSER_ALLOW_EVALUATE=1`.

**Panel** — `BrowserPanel.vue` picks CDP mode from `/browser/status` and falls
back to its iframe mode otherwise (`composables/browser-channel.ts` owns the
socket). Free size drives REAL device emulation
(`Emulation.setDeviceMetricsOverride`) and pointer coordinates map through the
emulated viewport, never through the screencast frame's pixel size (Chrome's
mobile emulation reports its own scale, measured 393x852 -> 554x1200); Open DevTools
Tools opens the inspector as a page the panel watches. There is NO approval gate
on browser actions — the panel IS the human's window on the same page (ZCode
parity); the external-path HITL gate still covers `terminal`/skills.

## Code Graph

CodeGraph MCP (`@colbymchenry/codegraph`, wired in `opencode.json`) indexes the repo into `.codegraph/codegraph.db` (gitignored) — a 20-language AST knowledge graph (Python/TS/Rust full; `.vue` gets no AST). One MCP tool, `codegraph_explore`, returns verbatim source + call paths (dynamic dispatch included) + blast radius. Auto-syncs on file events (2s debounce). CLI: `codegraph query|explore|callers|impact|status`. Rebuild index after big restructures: `codegraph init`. It is a snapshot — verify against source when editing.

## Code Intel Graph & Wiki Export

`agent/tools/code_intel/` now carries four edge families, all resolved by the same
two-pass name resolution (`indexer.py`): `call_edges` (unchanged), plus the
parallel `import_edges` / `inherit_edges` / `mixin_edges` tables created with
`CREATE TABLE IF NOT EXISTS` (an old index DB is upgraded in place — C1). The
extractor (`extract.py`) records Python imports/inheritance, TS/TSX named/default/
namespace imports plus `extends`/`implements` (interfaces are symbols), Rust
`use`/trait bounds/`impl Trait for Type`, and Go import paths + struct/interface
embedding. Module-scope edges use `importer_id = 0`; named-edge resolution prefers
the file's own language so a TS `Base` never links to a Python `Base`.

The RESEARCHER surface gained one tool, `path(symbol_a, symbol_b)` — a directed
bidirectional BFS over all four families (forward from A, backward from B,
`code_intel_call_graph_max_depth`) returning hops with `edge_type` and
`confidence` (`EXTRACTED` = resolved, `INFERRED` = name-only). It is an
independent implementation; `impact()` is untouched (C2) and still returns its
`depth` + `via` BFS view. `CalleeInfo`/`CallerInfo` gained a derived
`confidence` field alongside the unchanged `resolved` bool. Query-only methods
(exposed to the agent through `explore`/`path`, not new tools): `imports_of`,
`importers_of`, `inherits_from`, `subclasses_of`, `mixins_of`, `mixins_in_by`,
`god_nodes` (pure SQL degree) and `communities` / `community_of` (networkx
Louvain on demand with a connected-components fallback when networkx is absent).
The tool name is `path`; the tool set is `scope=code_intel` and never joins
`_MAIN_TOOLS_BUILDERS` (C5).

Both functional modes (`executor`, `explore`) receive the same full injected
tool face: the tree-sitter suite plus the nine LSP tools (`lsp_hover` is the
addition); the main agent does not. The runtime `SubagentToolRoleGate`
distinguishes the modes: write tools (`write_file`, `patch_file`,
`python_repl`, PTC) and mutating `lsp_rename(dry_run=False)` /
`lsp_format(write=True)` carry `metadata["subagent_roles"]=["executor"]` and
are refused in EXPLORE mode with the current mode named in the error. Read-only
tools declare both modes (or no restriction). A heavy investigation still
belongs in an `explore` child; the single-hop spawn allow-list is unchanged
because code-intel is local analysis and never spawns a child. The LSP manager's
shared pool is `lsp_max_concurrent_servers = 3`; `lsp_idle_shutdown_s` stays 300.

**Edit-time consistency and auto-diagnostics (2026-11-12)** — `LSPClient`
`sync_document` sends `didOpen` / `didChange` (FULL text) + `didSave`;
`patch_file`, `write_file`, `lsp_format(write=true)` and direct-file
`ast_grep_rewrite` call `agent/tools/pub_base/lsp_sync.py`, which pushes the new
bytes only to an ALREADY-ACQUIRED server (`LspServerManager.peek`; no server is
started, so LSP stays lazy). Identical content is a no-op, which also lets
`lsp_diagnostics` return its cache without waiting instead of depending on the
server republishing an unchanged file. `lsp_diagnostics` refreshes the server
from disk and waits for a NEW publish generation
(`diagnostics_generation` / `wait_diagnostics_since`), so an edit is never
analyzed as the previous version. A process-level registry
(`agent/tools/code_intel/lsp/diagnostics.py`) aggregates publishes per file,
tracks delivery per SESSION, and resets delivery only when the diagnostic
content actually changed; the `lsp_diagnostics` reminder source (priority 84,
`transient`, error severity only, capped by files/errors, session-root scoped)
injects the undelivered errors once per generation. The same edit path schedules
a debounced background diagnostics pass (`AUTO_DIAGNOSTICS_*` in the LSP
config) that appends an evidence row (`kind="lsp_diagnostics"`, `auto=true`);
`taskflow(action="finish")`'s regression gate replays those rows through
the LSP client (not the shell allowlist): pass → `unmark`, fail → `broken`, no
server/timeout → skipped. Robustness: a crashed server is restarted at most
`lsp_max_restarts` (default 3) times before the tools degrade to
tree-sitter/grep, and `-32801` ContentModified is retried with 500/1000/2000 ms
backoff (`lsp_content_modified_max_retries` / `_backoff_s`).

**LSP configuration layers (2026-11-12).** The server table is a three-layer
merge (`agent/tools/code_intel/lsp/config_merge.py`): builtin
`LSP["lsp_supported_servers"]` → skill `<skill_dir>/lsp.json` (only under a
`SKILL.md` in builtin/auto/plugins) → project `<project>/.sherry/lsp.json`,
precedence left-to-right with WHOLE-spec replacement. `effective_lsp_servers(root)`
returns `servers` + `sources` + the merged `enable` list + validation errors;
reads are mtime-cached. Every declaration is validated (bare executable
`command[0]`, shell-free argv, dot-prefixed extensions, bounded sizes/items);
the binary is still chosen only by the five-tier resolver, so a declaration
cannot inject an arbitrary path. The LSP tools acquire servers in the session's
PROJECT root (not the process cwd), which is the same key `pub_base/lsp_sync.py`
and the finish-time diagnostics replay use. The HTTP face
(`server/trigger/http/lsp_config.py` + `server/service/config/lsp.py`)
serves GET `/lsp/config`, GET/PUT/POST `/lsp/config/project` (POST = uploaded
JSON text), DELETE `/lsp/config/project/language` and POST `/lsp/config/test`
(a one-shot real `initialize` probe). The frontend is 系统配置 → LSP / 代码智能
(`LspConfigSection.vue`): a read-only builtin/skill table with installed state,
an editable project table, add/delete, `lsp.json` upload, and per-server test.
`config_merge` never starts a server; the tab's test button does, bounded by
the LSP start timeout and shut down immediately.

Kill-criteria decisions (2026-11-12): browser capture has no per-site opt-out —
the browser feature is itself opt-in and `SHERRY_BROWSER_DEBUG_CAPTURE=0` is the
global isolation switch; passive injection is already narrowed to error
severity, the session's project root and files/error caps (narrow it to the
current file only if noise appears); auto-diagnostics never starts a server at
edit time, so there is no cold-start stall, and the finish replay covers a
project whose server was reaped; a project with a false-positive-heavy checker
turns the evidence rows off with `AUTO_DIAGNOSTICS_ENABLED=0` (the passive
reminder keeps working). Wiki: `wiki/debug-loop/`.

`skills/builtin/code_wiki/scripts/core.py::export_wiki_from_index(repo_name,
db_path, index_truncated=..., tenant=None)` turns a code_intel SQLite DB into a
deterministic, zero-LLM human-readable structural wiki: README (tech stack,
directory map, hub symbols), architecture, directory-grouped module pages,
class diagram, getting-started, plus index/log/SCHEMA/frontmatter and state;
`sequences.md` stays LLM-owned (runtime flow is not in an AST) and an optional
LLM pass can deepen prose. Output defaults to `APP_HOME/wikis/code-wiki`
(`SHERRY_CODE_WIKI_DIR` / `SKILLS_TOOLING["code_wiki_home"]` override); `default`
keeps that root and other tenants write under `<root>/<tenant>/` after validation.
`init_repo_wiki` / `export_wiki_from_index` migrate state-marked legacy
`src/data/wiki` trees best-effort. It returns `{"fallback": True, "reason": ...}`
for a missing/empty index or unsupported languages. Caps live in
`SKILLS_TOOLING` (`code_wiki_export_*`); a capped index samples every top-level
directory, tests/vendor/test files are excluded, and `index_truncated` labels a
partial build. Modules are grouped by directory path (`grouping_engine:
"directory"`), not networkx Louvain communities.

## LLM Wiki Graph Layer

`skills/builtin/llm_wiki/` keeps markdown as the source of truth and adds a
derived graph at `wikis/llm-wiki/.wiki_graph.db` (`scripts/graph.py`, default
wiki root `APP_HOME/wikis/llm-wiki`; `SHERRY_WIKI_DIR` overrides; legacy
`src/data/wiki` migrates on `init_wiki()`): nodes for file stems and link targets,
edges for `[[wikilinks]]` (`[[Target|INFERRED]]` carries the tag; a plain link is
EXTRACTED), inline links, code-span mentions and optional frontmatter
`extracted_relations`; `extracted_entities` adds nodes. Scans skip adjacent
code_wiki trees carrying `.codewiki-state.json`; `scripts/maintenance.py` adds
`rebuild_index`, `rotate_log`, `check_index_completeness`, `stale_pages`, and
`lint_wiki` also reports `stale_pages`, `mermaid_issues`, `quality_signals`,
`contradictions`, and `tag_audit`.
`build_wiki_graph(force=False)` is incremental by file mtime, removes deleted
files' nodes/edges, and keeps positional compatibility with the existing
`save_source`/`search_wiki`/`lint_wiki` signatures (L1): each gained an optional
trailing `tenant` argument that scopes the wiki root. `scripts/graph_query.py` exposes `path` (undirected
bidirectional BFS), `god_nodes`, `explain`, `communities` (networkx Louvain or
connected components) and `query_graph` (ASCII words + CJK bigrams → node recall
→ 1-hop subgraph; no jieba dependency). `scripts/ingest.py::save_binary_source`
adds PDF (pypdf → pdftotext → mineru), image, audio, video, docx/xlsx (stdlib
ZIP/XML readers, no python-docx/openpyxl) and text ingest: one auxiliary-LLM
semantic pass (fail-open), a markdown source with the additive frontmatter, then
a graph refresh. `lint_wiki` appends a `graph` section (connectivity, confidence
split, low-confidence pages, god nodes) after its original ten checks (L7).

## Skill Index & Per-Role Visibility (`skills/loader.py`)

`scan_skills()` is the one skill index (`name` / `description` / `when_to_use` /
`when_not_to_use` / `location` / `scope` / `roles` / `active`), cached in
`skills_snapshot.json` (rebuilt at boot by `build_skills_snapshot()` and after
every `skill_manage` write). `get_skills_text` renders the prompt block,
`skill_list` reads the index live (`use_cache=False`), and `skill_view` reads the
target `SKILL.md` directly.

- `pip` skills: `pip_skill_dirs()` scans `site.getsitepackages()` and
  `getusersitepackages()` for `cli_anything/*/skills/SKILL.md` (CLI-Anything
  packages) and `scan_skills()` appends them read-only after the repo roots —
  never copied into `skills/`. Entries carry `source: "pip"` (repo entries are
  `builtin` / `auto` / `plugins`), the virtual location
  `./skills/pip/<app>/SKILL.md`, and are active by default; a same-name repo
  skill wins. `SHERRY_PIP_SKILLS=0` disables the scan (the test suite's autouse
  fixture sets it). `skill_view` reads the package path directly and returns the
  virtual `path`; `GET /skills/skills/pip/<app>/SKILL.md` resolves the same
  virtual path with app/rest traversal checks; `skills_disk_to_category["pip"]
  = "third_party"`. A newly installed package enters the index after the next
  snapshot rebuild (boot or any skill write). Tests:
  `tests/skills/test_pip_skills.py`.
- `scope` (all / main_only / subagent_only) separates the main agent from
  subagents.
- Discovery is root-contained AFTER resolution: `is_allowed_skill_path` resolves
  BOTH the candidate and the skills root before `relative_to`, so a symlinked
  `SKILL.md` or skill directory that lexically sits under builtin/auto/plugins
  but resolves outside the tree is ignored (an unresolvable path fails closed),
  while a symlink resolving back inside — or a symlinked root itself — stays
  allowed.
- `roles` is ORTHOGONAL: a list of functional-role names (`executor` /
  `explore`; legacy general/researcher/librarian are normalized). Absent =
  every role (the backward-compatible default); present = only the listed
  roles may see the skill.
  `skill_manage._validate_frontmatter` refuses a non-list value or an unknown
  role name; the loader's all-invalid fallback reads as absent (fail-open
  visibility — the write path is the strict gate).
- The role reaches the tools through the spawn tool policy:
  `apply_tool_policy(..., caller_role=...)` stamps `metadata["caller_role"]`
  next to `caller_scope`; `_assemble_child_tools` passes the child's resolved
  mode (`executor` / `explore`). `skill_list` / `skill_view`
  pass the stamp to `skill_visible_to(skill, caller_scope, caller_role)`;
  `skill_view`'s not-found hints and the delegate `load_skills` validation use
  the same filter. `agent.tools.pub_base.skill_utils.skill_visible_to` and the
  loader's duplicated `_skill_visible_to` are kept in lockstep.
- Builtins tagged today: `multimodal_rag` and `llm_wiki`
  (`[explore]` — the read-only mode), `bugfix-contract` (`[executor]`). The multimedia chain
  and `code_wiki` stay untagged (all-visible) on purpose. The skill-review
  prompt tells new skills to declare `roles` when the procedure is role-specific.
- `scope` is assigned DELIBERATELY by that same review prompt: omitted by
  default (visible to main + subagents), `main_only` only for procedures that
  depend on main-agent-only capabilities, `subagent_only` only for a pure
  worker playbook. The judge's `scope_valid` field fails a contradictory scope
  (the prompt and the judge came from the pre-role skill index, where auto
  skills silently defaulted to all).

## WASM Plugins (`agent/tools/wasm_plugin/`)

In-process, cross-language functions filling the gap between skills (no code)
and MCP servers (external processes). One plugin =
`APP_HOME/wasm_plugins/<name>/{plugin.json, module.wasm}`; discovery wraps each
enabled plugin as a `wasm__<name>` tool (`build_wasm_tools` is registered in
`_MAIN_TOOLS_BUILDERS` next to MCP). Fail-open per plugin: a bad manifest or
module is logged and skipped, never blocks the rest.

- **Public interface**: `build_wasm_tools()`; `WasmPlugin` / `WasmPluginError`
  from `host.py`; `Capabilities` / `CapabilityDeniedError` / `require_*` from
  `security.py`. Management API: `server/service/wasm_plugin_service.py` +
  `server/trigger/http/wasm_plugins.py`; frontend asset-library WASM tab.
- **Internal architecture**: `discovery.py` validates manifests, module magic
  bytes and size, and reads `.state.json` enable flags; `host.py` compiles the
  module (cached per plugin), builds a fresh `Store` per invocation, configures
  WASI preopens/env from the manifest, injects ONLY granted host functions, and
  runs with fuel + memory + timeout ceilings; `tool.py` converts the JSON
  Schema args to a Pydantic model, gates the call through `MAIN` lane and
  stamps conservative metadata; `metadata.py` holds the defaults.
- **Invariants**: capabilities are deny-by-default (no declaration = no host
  function); paths are absolute guest paths matched per-segment (`**` spans
  directories, `*` does not); Python exceptions MUST NOT cross into wasmtime's
  C callback trampoline — `host.py` captures them in `host_errors` and surfaces
  after the WASM run (otherwise wasmtime 51 aborts the process with SIGABRT);
  `FuncType` objects must be created per invocation (they cache the engine they
  were first used with in wasmtime 51, or `define_func` aborts); host-return and
  WASI-stdout result channels are kept separate.
- **Common mistakes**: assuming `Module.from_file` accepts a binary WASM in
  wasmtime 51 (it forwards to WAT parsing — construct `Module(engine, bytes)`);
  treating WASI config stdio/env/argv as methods (they are set-only
  properties); adding a config TypedDict without syncing the 4-language
  registry counts (94 → 95) and AGENTS counts; forgetting that
  `handle_tool_error=True` turns `ToolException` into an error string, not a
  raised exception.

## Tool Scaffolding (`agent/tools/tool_scaffolding.py`)

Required-tool enforcement, symmetric with middleware scaffolding
(`agent/middlewares/scaffolding.py` + `validate_required_middleware`). While the
existing tool policies are all NEGATIVE gates (`main_only` scope drops, deny /
allow lists, `DEFAULT_SUBAGENT_BLOCKED_TOOLS`), tool scaffolding is the POSITIVE
baseline: a safety-critical tool silently dropped from a builder or a child
whitelist aborts the build instead of shipping a weakened agent.

- **Identity**: `tool.name` strings, not class objects or builder functions —
  tools are rebuilt per `build_main_tools()` call, and allow/deny/scope already
  use `tool.name` as the canonical key. One builder may produce several tools,
  so the spec granularity is the tool name.
- **Single source of truth**: `REQUIRED_TOOL_SPECS` declares `ToolSpec(name,
  required_in, rationale)`; `MAIN_REQUIRED_TOOLS` and `CHILD_REQUIRED_TOOLS` are
  derived from `required_in`. `_validate_spec_table()` runs at import time
  (unique names + non-empty rationale + both chains non-empty).
- **Current baseline**: MAIN = `{memory, taskflow, todo, compact_now, read_file,
  search_files}`; CHILD = `{read_file}`. CHILD is intentionally a single
  universal minimum so a legitimate narrow role whitelist is not killed;
  `taskflow` is `scope=main_only` and `search_files` is not universally
  granted to child whitelists, so both stay out of CHILD; role-gated child
  injections (code_intel / lsp /
  ast_grep / ptc) and dynamic MCP/WASM tools stay outside the static baseline.
- **Validation points**: `agent/core.py::_build_graph` calls
  `validate_required_tools(get_agent_tools(), chain="main", ...)` and
  `child_agent_factory.py::_build_child_agent` calls it on `final_tools` (after
  policy + injection), both immediately before `create_agent(...)` and raising
  `ToolScaffoldingViolationError`. Startup-time assertion only — never on the
  per-turn hot path.
- **Common mistakes**: adding a required tool to CHILD that is `main_only` or
  blocked for LEAF roles; assuming a builder that fail-opens to an empty list
  can be a required tool; forgetting to update `REQUIRED_TOOL_SPECS` when
  renaming a `@tool("name")` / `name: str = "..."` declaration.
