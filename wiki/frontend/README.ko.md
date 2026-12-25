# 프론트엔드 개발 및 최적화 가이드

EMA AI Agent 프론트엔드는 `client/`에 있습니다. Nuxt 4, Vue 3, TypeScript로 만든 streaming SPA이며 일반 browser와 Tauri 2 desktop에서 함께 실행됩니다. 이 문서는 개발, debug, 성능 개선을 위한 시작점입니다.

## 기술 스택과 실행 경계

| 계층 | 현재 구현 | 최적화 관점 |
| :--- | :--- | :--- |
| 앱 | Nuxt 4, `ssr: false`, Vite, Vue 3, TypeScript | route lifetime와 bundle size |
| 상태 | Pinia 4, `pinia-plugin-persistedstate` | store 책임, persistence 크기, reactive 범위 |
| UI | PrimeVue 4 Aura Noir preset, Tailwind CSS 4, SCSS | theme, CSS 크기, overlay stacking |
| 통신 | `ofetch`, native WebSocket, Tauri `invoke`/Events | reconnect, 중복 subscription, frame reducer |
| 로컬 데이터 | Dexie 4 / IndexedDB | cache-first, paging, migration, batch write |
| desktop | Tauri 2 + Rust, Python backend 관리 | IPC/HTTP 경계와 package resource |
| 테스트 | Vitest, Vue Test Utils, Playwright, `vue-tsc`, dpdm | unit, integration, FSM, E2E, circular import |

agent 업무 로직은 Python `server/`에 있고, 프론트엔드는 interaction, stream reduction, cache, 화면, desktop bridge를 담당합니다. component에 protocol을 복사하지 말고 `composables/`, `stores/`, `types/backend/`를 재사용합니다.

## 실행, debug, build

### Browser 개발

```powershell
cd client
pnpm install
pnpm dev
```

Nuxt는 `http://localhost:3000`에서 실행됩니다. 별도 terminal에서 backend를 실행합니다.

```powershell
uv run python -m server
```

기본 backend는 `http://127.0.0.1:8080`입니다. 다른 주소는 `client/.env`의 `VITE_API_BACK_URL`로 지정합니다. `requestApi.ts`와 WebSocket 계층이 이 값을 사용합니다.

### 자주 쓰는 명령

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

`pnpm build`는 SPA bundle을 만듭니다. desktop package 전에는 `pnpm build:desktop` 또는 `pnpm generate`를 사용합니다. 문제를 찾을 때 backend health, Network의 REST/WS, Vue state, Tauri Rust log 순서로 확인하고 `turn_id`와 `session_id`를 기록합니다.

desktop package를 조사할 때 `frontendDist`, `client/src-tauri/`, `AGENTS/fleet.md`도 확인합니다.

### 디버그 순서

backend health, Network의 REST/WS, Vue state, Tauri Rust log 순서로 확인하며 stream 문제에는 `turn_id`, `session_id`, frame type, reconnect 횟수를 기록합니다.
browser에서는 `http://localhost:8080`과 `bridge.ts`의 browser branch도 확인합니다.

## 디렉터리와 책임

```text
client/
├── app/pages/                 # route와 main workspace
├── app/pages/home/components/ # chat, sidebar, tool, settings panel
├── app/components/            # cross-page component
├── app/composables/           # HTTP, WS, bridge, cache, stream logic
├── app/stores/                # shared / persisted state
├── app/types/backend/         # backend protocol type
├── app/i18n/locales/          # zh/en/ja/ko dictionary
├── app/common/                # layout 계산과 shared utility
├── app/plugins/               # auth, shortcut, error, client log
├── src-tauri/                 # Tauri 2 Rust shell
├── e2e/                       # packaged application test
├── scripts/                   # i18n와 Mermaid check
├── nuxt.config.ts             # SPA, module, theme, port, CSS
└── package.json               # command 정의
```

page component는 orchestration과 presentation에 집중합니다. request와 state reduction은 composable/store에, 순수 계산은 `common/` 또는 `utils/`에 두면 happy-dom에서 테스트하기 쉽습니다.

## 앱 shell과 3열 layout

entry는 `app.vue` → `layouts/default.vue` → `pages/home/index.vue` → `pages/home/index/[sid].vue`입니다. `home/index.vue`는 left navigation, middle chat, right panel, toolbar, overlay를 관리하고 session page는 message stream과 HITL을 관리합니다.

```text
┌──────────────────┬──────────────────────────────┬──────────────────┐
│ Left             │ Middle                       │ Right            │
│ SessionSidebar   │ NuxtPage / ChatBox           │ RightSidebar     │
│ nav registry     │ session/[sid]                │ panel tabs       │
│ files/Git/chat   │ messages, input, HITL         │ tools, context    │
└──────────────────┴──────────────────────────────┴──────────────────┘
```

PrimeVue `Splitter`는 사용하지 않습니다. left는 약 280px floor와 half viewport ceiling, middle은 `max(320px, 35% viewport)`, right는 약 280px floor와 65% ceiling을 갖습니다. `common/layout.ts`, sidebar stores, `use-auto-collapse.ts`가 계산합니다. collapsed는 width가 아닌 state이며 `storeToRefs` writable ref를 사용하고 `computed`로 대체하지 않습니다. `fixed inset-0`, `min-width`, `overflow-hidden`, `shrink`와 480/360 threshold를 깨뜨리면 안 됩니다. 자세한 규칙은 `AGENTS/frontend.md`에 있습니다.

## 데이터 흐름과 상태 경계

### HTTP, WebSocket, Tauri bridge

`composables/requestApi.ts`는 HTTP, `composables/ws.ts`는 session/subagent socket, `composables/bridge.ts`는 browser/Tauri 선택을 담당합니다.

```text
component event
  → composable / store action
  → requestApi / ws / bridge
  → Python REST, WS, 또는 Rust IPC
  → store reduction
  → reactive Vue view
```

desktop 일부 core command는 `invoke()`와 Tauri Events를 사용하지만 cron, skills, channels, logs, environment는 `fetchApi`를 사용할 수 있습니다. 모든 기능에 Rust command가 있는 것은 아닙니다.

### Streaming chat

`text`, `reasoning`, `tool_start`, `tool_end`, `tool_result`, `hitl_request`, `done`, `error` frame을 `use-chat-stream.ts`와 `agent-socket-frames.ts`가 reduction합니다. `turn_id`/`session_id`로 routing하며 현재 보이는 page만 기준으로 삼지 않습니다. trajectory, TaskFlow, subagent, meeting은 별도 reducer입니다.

### Pinia와 composables

Pinia는 여러 page에서 공유하거나 persistence가 필요한 state, composable은 request flow, socket lifetime, browser API, 재사용 가능한 local process를 가집니다. `use-chat-stream`과 `use-trajectory-stream`은 이 계층에 두고 component는 template과 local display state를 가집니다. `mitt`는 일회성 UI event이며 durable state나 stream reducer의 대체가 아닙니다.

## Cache, persistence, i18n

`composables/db.ts`는 Dexie IndexedDB를 관리하며 message, character, background, subagent run, browser visit, command history를 저장합니다. history는 cache-first로 기존 turn을 먼저 보여주고 누락 page를 요청합니다. 새 table/index에는 Dexie migration과 bounded batch write가 필요합니다.

Pinia persistence 기본 저장소는 localStorage입니다. panel width와 active tab 같은 작은 설정만 저장하고 socket, 큰 message list, temporary frame은 저장하지 않습니다. dictionary는 `app/i18n/locales/{zh,en,ja,ko}.json`이며 네 언어의 key, placeholder, namespace를 맞춥니다. `pnpm check:i18n`을 실행합니다.

## 테스트와 품질 gate

| 목표 | command | 대상 |
| :--- | :--- | :--- |
| type | `pnpm typecheck` | props, emit, return, protocol type |
| unit | `pnpm test:unit` | utility, store, composable, reducer |
| integration | `pnpm test:integration` | SFC, page orchestration, mock backend |
| FSM | `pnpm test:fsm` | transition, lifecycle, recovery |
| scenario | `pnpm test:scenario` | multi-step interaction |
| recovery | `pnpm test:recovery` | disconnect, refresh, reconnect |
| dependency | `pnpm run dpdm` | `app` circular import |
| package | `pnpm test:e2e:packaged -- --app <path>` | Tauri WebDriver flow |

stream 변경에는 reducer 또는 integration test를, layout 변경에는 size, collapse/expand, KeepAlive test를 추가합니다. i18n 변경 후 `check:i18n`을 실행합니다.

## 프론트엔드 최적화 workflow

1. bottleneck을 rendering, reactivity, network, cache, bundle, IPC로 분류합니다.
2. Performance/Network, Vue Devtools, client log로 baseline을 기록합니다.
3. state owner가 component, Pinia, Dexie, WebSocket reducer 중 무엇인지 확인합니다.
4. message list, tool card, right panel에서 repeated render, 넓은 reactive dependency, virtualization 부족, deep copy를 확인합니다.
5. stream에서 duplicate reduction, reconnect listener, navigation 뒤 socket cleanup을 확인합니다.
6. build에서는 dynamic import, third-party entry, `nuxt.config.ts`, Tauri output을 확인합니다.
7. focused test, `typecheck`, `dpdm`, recovery/FSM, i18n/document gate를 실행합니다.

권장 변경 경계는 protocol type → composable/store → page component → integration test입니다. Python API도 바꾸면 backend HTTP/WS test를 추가합니다.

## 주요 파일 색인

| 관점 | file |
| :--- | :--- |
| Nuxt와 theme | `client/nuxt.config.ts` |
| entry | `client/app/app.vue`, `client/app/layouts/default.vue` |
| workspace shell | `client/app/pages/home/index.vue` |
| session page | `client/app/pages/home/index/[sid].vue` |
| request와 bridge | `client/app/composables/requestApi.ts`, `client/app/composables/bridge.ts`, `client/app/composables/ws.ts` |
| local cache | `client/app/composables/db.ts`, `client/app/composables/messages.ts` |
| three-column layout | `client/app/common/layout.ts`, `client/app/common/floating-window.ts`, `client/app/stores/sidebar-width.ts`, `client/app/stores/right-sidebar.ts` |
| shared state | `client/app/stores/` |
| protocol type | `client/app/types/backend/` |
| frontend test | `client/app/**/__tests__/`, `client/app/pages/**/__tests__/` |
| 상세 규칙 | `AGENTS/frontend.md`, `client/README.md` |

## 작업 공간과 로딩

`/home` 에서 프리셋을 선택하거나 작업, 최근 대화 및 스킬을 검색합니다. 대화를 열면 명령 팔레트에서 대화 도구를 찾을 수 있습니다. 메뉴에서 라이트, 다크 또는 시스템을 선택합니다. 좁은 화면에서는 뒤로 가기 화살표로 편집기에서 대화로 돌아옵니다. 너비가 760 px 미만이면 탐색 창이 전체 화면을 사용합니다. 최대화해도 대화 인스턴스는 유지됩니다.

공통 색상은 `client/app/assets/css/workbench.css` 와 PrimeVue `WorkbenchPreset` 에서 관리합니다. `/icons` 에서 SVG를 확인합니다. 전문가, 팀 및 회의의 데모 표시는 실제 데이터 소스를 따릅니다. 작업 보드는 현재 대화를 사용합니다.

Chrome 및 Node 24 환경에서 `client` 폴더로 이동한 뒤 `pnpm build` 와 `node scripts/workbench-probe.mjs sample 3` 을 순서대로 실행합니다. 기본 로컬 API 주소, 모의 기록 두 개와 모의 WebSocket 이벤트를 사용합니다. 결과는 `temp/redesign/sample` 에 저장됩니다. 사용자 지정 API 주소에서는 실행하지 마세요.

