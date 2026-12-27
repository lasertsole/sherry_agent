# Frontend Engineering and Optimization Guide

This page is the engineering entry point for the EMA AI Agent frontend. The source lives in `client/`. It is a Nuxt 4 shell, Vue 3 view layer, and streaming SPA that runs in both a browser and a Tauri desktop shell.

## Stack and runtime boundary

| Layer | Current implementation | Optimization focus |
| :--- | :--- | :--- |
| Application | Nuxt 4, `ssr: false`, Vite, Vue 3, TypeScript | route lifetime, no hydration work, first bundle |
| State | Pinia 4 + `pinia-plugin-persistedstate` | store ownership, persistence size, reactive fan-out |
| UI | PrimeVue 4 Aura with a Noir preset, Tailwind CSS 4, SCSS mixins | theme consistency, CSS size, overlay stacking |
| Network | `ofetch` HTTP, native WebSocket, Tauri `invoke`/Events | reconnects, duplicate subscriptions, frame reduction |
| Local data | Dexie 4 / IndexedDB | cache-first reads, paging, migrations, batched writes |
| Desktop | Tauri 2 + Rust; the shell manages Python | IPC versus HTTP, bundle resources, process lifetime |
| Tests | Vitest, Vue Test Utils, Playwright, `vue-tsc`, dpdm | unit/integration/FSM/packaged E2E and cycles |

The frontend does not own agent business logic. Python `server/` provides REST and WebSocket APIs; the frontend owns interaction, stream reduction, caching, presentation, and desktop bridging. Reuse `composables/`, `stores/`, and `types/backend/` instead of copying protocols into components or editing Dexie tables directly.

## Start, debug, and build

### Browser development

```powershell
cd client
pnpm install
pnpm dev
```

The Nuxt server is fixed at `http://localhost:3000`. In another terminal:

```powershell
uv run python -m server
```

The default backend is `http://127.0.0.1:8080`. Set `VITE_API_BACK_URL` in `client/.env` to use another backend. `requestApi.ts` and the WebSocket layer read it. The Nuxt config binds to localhost and uses a strict port because Tauri development depends on the same address.

### Common commands

```powershell
pnpm typecheck
pnpm test:unit
pnpm test:integration
pnpm test:fsm
pnpm test:scenario
pnpm test:recovery
pnpm run dpdm
pnpm build
pnpm preview
```

`pnpm build` produces the SPA bundle. Use `pnpm build:desktop`/`pnpm generate` before a desktop package to produce `frontendDist`. Packaged tests also require Tauri, Rust, and prepared Python backend resources; see `client/src-tauri/` and `AGENTS/fleet.md`.

### Debug order

1. Confirm backend health and access to `http://localhost:8080`.
2. Inspect REST responses, WebSocket close codes, and reconnect counts in Network tools.
3. Locate the component, then inspect its Pinia store or composable state source.
4. For stream issues record `turn_id`, `session_id`, frame type, and reduced client state instead of only the final text.
5. For desktop issues reproduce the browser path first, verify the `bridge.ts` branch, then inspect Rust IPC and process logs.

## Directory responsibilities

```text
client/
├── app/
│   ├── pages/                 # routes; home is the main workspace
│   ├── pages/home/components/ # chat, sidebars, tools, and settings panels
│   ├── components/            # cross-page components such as CommandPalette
│   ├── composables/           # HTTP, WS, bridge, cache, and stream logic
│   ├── stores/                # shared and persisted state
│   ├── types/backend/         # backend protocol types
│   ├── i18n/locales/          # central zh/en/ja/ko dictionaries
│   ├── common/                # layout math, floating windows, shared utils
│   ├── assets/css/            # Tailwind entry and global SCSS
│   └── plugins/               # auth, shortcuts, errors, and client logging
├── src-tauri/                 # Tauri 2 Rust desktop shell
├── e2e/                       # packaged-app E2E runner and mocks
├── scripts/                   # i18n and Mermaid checks
├── nuxt.config.ts             # SPA, modules, theme, port, and CSS config
└── package.json               # development, test, and build scripts
```

Keep page components focused on orchestration and presentation. Put reusable requests and state reduction in composables/stores; put pure calculations in `common/` or `utils/` so they can be tested directly in happy-dom.

## App shell and three-column layout

The entry chain is `app.vue` → `layouts/default.vue` → `pages/home/index.vue` → `pages/home/index/[sid].vue`. `home/index.vue` owns the workspace shell: navigation, session/chat/right-panel columns, toolbar, global overlays, and nested routing. The session page owns one conversation stream and HITL interaction.

```text
┌──────────────────┬──────────────────────────────┬──────────────────┐
│ Left             │ Middle                       │ Right            │
│ SessionSidebar   │ NuxtPage / ChatBox           │ RightSidebar     │
│ nav registry     │ session/[sid]                │ panel tabs       │
│ files/Git/chat   │ messages, input, HITL         │ tools, context    │
└──────────────────┴──────────────────────────────┴──────────────────┘
```

This is not a PrimeVue `Splitter`. `common/layout.ts` and the two sidebar stores calculate the bands: the left column has an approximately 280px floor and half-viewport ceiling; the middle is at least `max(320px, 35% viewport)`; the right has an approximately 280px floor and 65% viewport ceiling, less the left column and middle floor. `use-auto-collapse.ts` retracts the right and left columns around the 480px/360px thresholds.

Keep these constraints when optimizing layout:

- collapsed is state, not a new persisted width; expansion restores the saved width.
- Writable `collapsed` refs must come from `storeToRefs`, not a readonly `computed`.
- Right-sidebar maximization is `fixed inset-0` and must not be broken by ordinary `min-width`/`shrink` styles.
- A panel should have one scroll owner; preserve `min-h-0` in the flex chain.
- A floating chat window must not be clipped by parent `overflow-hidden` because toolbar popovers open upward.
- Extend sidebars through the nav and right-sidebar tab registries instead of adding a second dispatcher in the shell.

Detailed layout and shortcut rules are in `AGENTS/frontend.md`.

## Data flow and state boundaries

### HTTP, WebSocket, and Tauri bridge

`composables/requestApi.ts` wraps HTTP; `composables/ws.ts` owns session and subagent sockets; `composables/bridge.ts` selects browser or Tauri paths. When adding an API call, first decide which channel it belongs to:

```text
component event
  → composable / store action
  → requestApi / ws / bridge
  → Python REST, WS, or Rust IPC
  → store reduction
  → reactive Vue view
```

Browser mode uses HTTP plus native WebSocket. Desktop mode routes some core commands through `invoke()` and Tauri Events, while heartbeat, cron, skills, channels, logs, and environment configuration still use `fetchApi`. Do not assume every desktop feature has a Rust command.

### Streaming chat

Chat frames include `text`, `reasoning`, `tool_start`, `tool_end`, `tool_result`, `hitl_request`, `done`, `error`, and recovery frames. `use-chat-stream.ts`/`agent-socket-frames.ts` reduce them into the active session; `messages.ts` loads history cache-first by turn page.

Route stream state by `turn_id`/`session_id`, never by the currently visible page. A KeepAlive page may remain mounted, so an old page must not consume a new session's frames. Trajectory, TaskFlow, subagents, and meetings have separate socket/store reducers; do not mix them into the chat message list.

### Pinia versus composables

- Store: shared, persisted, or multi-page state such as connections, sidebars, tasks, and thinking levels.
- Composable: a request flow, socket lifetime, browser API, or reusable local process such as `use-chat-stream` and `use-trajectory-stream`.
- Component: inputs, outputs, template, and local presentation state; do not assemble protocol payloads in templates.
- `mitt`: decoupled one-shot UI events, not durable state or stream reduction.

## Cache, persistence, and i18n

`composables/db.ts` uses Dexie for IndexedDB tables containing messages, character profiles, backgrounds, subagent runs, browser visits, and command history. History is cache-first: render available turns, then request missing pages. New tables or indexes need a Dexie migration and bounded batch writes.

Pinia persistence uses localStorage by default. Persist small preferences such as panel widths and active tabs; do not persist sockets, large message lists, temporary frames, or data that can be rebuilt.

Central dictionaries are `app/i18n/locales/{zh,en,ja,ko}.json`. All four files must have identical keys, interpolation placeholders, and root namespaces. Component `<i18n lang="json">` blocks also need all four languages. Run `pnpm check:i18n` for static keys and language alignment. Never hard-code user-visible text in Vue templates or stores.

## Tests and quality gates

| Goal | Command | Best for |
| :--- | :--- | :--- |
| Types | `pnpm typecheck` | Vue props, emits, composable returns, protocol types |
| Unit | `pnpm test:unit` | utils, stores, composables, pure reducers |
| Integration | `pnpm test:integration` | real SFCs, page orchestration, mocked backend |
| FSM | `pnpm test:fsm` | transitions, lifecycle, connection recovery |
| Scenario | `pnpm test:scenario` | multi-step user flows and cross-module interaction |
| Recovery | `pnpm test:recovery` | disconnect, refresh, reconnect, persistence recovery |
| Dependencies | `pnpm run dpdm` | circular imports under `app` |
| Package | `pnpm test:e2e:packaged -- --app <path>` | Tauri/packaged WebDriver flows |

Every stream change should add a reducer or integration test. Layout changes should cover sizing, collapse/expand, and KeepAlive. i18n changes should run `check:i18n`. Use client mocks for deterministic tests instead of requiring a live model.

## Frontend optimization workflow

1. Classify the bottleneck as rendering, reactivity, network, cache, bundle size, or desktop IPC.
2. Record a baseline with browser Performance/Network tools, Vue Devtools, and client logs; keep session and turn identifiers.
3. Find the state owner: component state, Pinia, Dexie, or a WebSocket reducer. Do not hide incorrect ownership behind memoization or throttling.
4. For message lists, tool cards, and right panels, inspect repeated renders, broad reactive dependencies, missing virtualization, and deep object copies.
5. For streaming paths, check duplicate reduction, duplicate reconnect listeners, and socket cleanup after navigation.
6. For builds, inspect dynamic imports, third-party entry points, `nuxt.config.ts` ignore rules, and Tauri output instead of patching bundler output directly.
7. Run focused tests, then `typecheck`, `dpdm`, the relevant recovery/FSM scenario, and the four-language i18n/doc gates.

The preferred change boundary is protocol types → composable/store → page component → integration test. If a Python API also changes, add the matching backend HTTP/WS test and record compatibility.

## Key file index

| Concern | File |
| :--- | :--- |
| Nuxt and theme | `client/nuxt.config.ts` |
| App entry | `client/app/app.vue`, `client/app/layouts/default.vue` |
| Workspace shell | `client/app/pages/home/index.vue` |
| Session page | `client/app/pages/home/index/[sid].vue` |
| Requests and bridge | `client/app/composables/requestApi.ts`, `client/app/composables/bridge.ts`, `client/app/composables/ws.ts` |
| Local cache | `client/app/composables/db.ts`, `client/app/composables/messages.ts` |
| Three-column layout | `client/app/common/layout.ts`, `client/app/common/floating-window.ts`, `client/app/stores/sidebar-width.ts`, `client/app/stores/right-sidebar.ts` |
| Shared state | `client/app/stores/` |
| Protocol types | `client/app/types/backend/` |
| Frontend tests | `client/app/**/__tests__/`, `client/app/pages/**/__tests__/` |
| Detailed rules | `AGENTS/frontend.md`, `client/README.md` |

## Workspace navigation and loading

Open `/home` to start from a preset or search actions, recent chats and skills. The command palette also lists panels for the open session. Open the menu to choose Light, Dark or System. On narrow screens, return from an editor with its back arrow. Below 760 px navigation occupies the screen. A maximized panel still uses the original floating chat instance.

The shared colors live in `client/app/assets/css/workbench.css`. PrimeVue uses `WorkbenchPreset`. Check the SVG set at `/icons`. Demo badges reflect the current transport for experts, teams and meetings. The task board reads the active session.

From `client`, run `pnpm build` and then `node scripts/workbench-probe.mjs sample 3` with local Chrome and Node 24. The fixture uses the default loopback API address, two synthetic histories and simulated WebSocket events. Screenshots and measurements go to `temp/redesign/sample` at the repository root. Do not use this probe with a custom API endpoint.

