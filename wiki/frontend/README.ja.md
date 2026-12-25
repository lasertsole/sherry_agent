# フロントエンド開発と最適化ガイド

EMA AI Agent のフロントエンドは `client/` にあります。Nuxt 4、Vue 3、TypeScript で作られた streaming SPA で、通常のブラウザと Tauri 2 デスクトップの両方で動作します。このページは開発、デバッグ、性能改善の入口です。

## 技術スタックと実行境界

| 層 | 現在の実装 | 最適化の観点 |
| :--- | :--- | :--- |
| アプリ | Nuxt 4、`ssr: false`、Vite、Vue 3、TypeScript | route lifecycle、bundle size、hydration 不要の利点 |
| 状態 | Pinia 4、`pinia-plugin-persistedstate` | store の責務、永続化サイズ、reactive 依存 |
| UI | PrimeVue 4 Aura の Noir preset、Tailwind CSS 4、SCSS | theme、CSS サイズ、overlay の stacking |
| 通信 | `ofetch`、native WebSocket、Tauri `invoke`/Events | reconnect、重複購読、frame reducer |
| ローカル | Dexie 4 / IndexedDB | cache-first、paging、migration、batch write |
| desktop | Tauri 2 + Rust、Python backend process | IPC/HTTP 境界と package resource |
| test | Vitest、Vue Test Utils、Playwright、`vue-tsc`、dpdm | unit、integration、FSM、E2E、循環依存 |

agent の業務ロジックは Python `server/` にあります。frontend は入力、stream frame の reduction、cache、表示、desktop bridge を担当します。component に protocol を複製せず、`composables/`、`stores/`、`types/backend/` を再利用してください。

## 起動、デバッグ、build

### Browser 開発

```powershell
cd client
pnpm install
pnpm dev
```

Nuxt は `http://localhost:3000` で起動します。別 terminal で backend を起動します。

```powershell
uv run python -m server
```

既定の backend は `http://127.0.0.1:8080` です。別の宛先には `client/.env` の `VITE_API_BACK_URL` を使います。`requestApi.ts` と WebSocket 層が読み込みます。

### よく使うコマンド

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

`pnpm build` は SPA bundle を作ります。desktop package の前には `pnpm build:desktop` または `pnpm generate` を使います。調査は backend health、Network の REST/WS、Vue state、最後に Tauri Rust log の順で行い、`turn_id` と `session_id` を記録します。

desktop の `frontendDist` と `client/src-tauri/`、`AGENTS/fleet.md` も package 調査の対象です。

### デバッグ順序

backend health、Network の REST/WS、Vue state、Tauri Rust log の順で確認し、stream の調査では `turn_id`、`session_id`、frame type、reconnect 回数を記録します。
browser では `http://localhost:8080` と `bridge.ts` の browser branch も確認します。

## ディレクトリと責務

```text
client/
├── app/pages/                 # route と main workspace
├── app/pages/home/components/ # chat、sidebar、tool、settings panel
├── app/components/            # cross-page component
├── app/composables/           # HTTP、WS、bridge、cache、stream logic
├── app/stores/                # shared / persisted state
├── app/types/backend/         # backend protocol type
├── app/i18n/locales/          # zh/en/ja/ko dictionary
├── app/common/                # layout math と shared utility
├── app/plugins/               # auth、shortcut、error、client log
├── src-tauri/                 # Tauri 2 Rust shell
├── e2e/                       # packaged application test
├── scripts/                   # i18n と Mermaid check
├── nuxt.config.ts             # SPA、module、theme、port、CSS
└── package.json               # command 定義
```

page component は orchestration と presentation に絞ります。request と state reduction は composable/store、純粋な計算は `common/` または `utils/` に置くと happy-dom でテストできます。

## アプリ shell と三列 layout

entry は `app.vue` → `layouts/default.vue` → `pages/home/index.vue` → `pages/home/index/[sid].vue` です。`home/index.vue` は左 navigation、中央 chat、右 panel、toolbar、overlay を管理し、session page は message stream と HITL を管理します。

```text
┌──────────────────┬──────────────────────────────┬──────────────────┐
│ Left             │ Middle                       │ Right            │
│ SessionSidebar   │ NuxtPage / ChatBox           │ RightSidebar     │
│ nav registry     │ session/[sid]                │ panel tabs       │
│ files/Git/chat   │ messages, input, HITL         │ tools, context    │
└──────────────────┴──────────────────────────────┴──────────────────┘
```

PrimeVue `Splitter` は使いません。左は約 280px floor と half viewport ceiling、中央は `max(320px, 35% viewport)`、右は約 280px floor と 65% ceiling です。`common/layout.ts`、`stores/sidebar-width.ts`、`stores/right-sidebar.ts`、`use-auto-collapse.ts` が境界を計算します。collapsed は width ではなく state であり、`storeToRefs` の writable ref を使い、`computed` だけで置き換えません。`fixed inset-0`、`min-width`、`overflow-hidden`、`shrink` を使う右 panel の mode と、480/360 threshold を壊さないことが重要です。詳細は `AGENTS/frontend.md` を参照してください。

## データフローと状態境界

### HTTP、WebSocket、Tauri bridge

`composables/requestApi.ts` は HTTP、`composables/ws.ts` は session/subagent socket、`composables/bridge.ts` は browser/Tauri 選択を担当します。

```text
component event
  → composable / store action
  → requestApi / ws / bridge
  → Python REST、WS、または Rust IPC
  → store reduction
  → reactive Vue view
```

desktop の一部 core command は `invoke()` と Tauri Events を使いますが、cron、skills、channels、logs、environment は `fetchApi` を使う場合があります。全機能に Rust command があるとは限りません。

### Streaming chat

`text`、`reasoning`、`tool_start`、`tool_end`、`tool_result`、`hitl_request`、`done`、`error` frame を `use-chat-stream.ts` と `agent-socket-frames.ts` が reduction します。`turn_id`/`session_id` で routing し、表示中 page だけを根拠にしないでください。trajectory、TaskFlow、subagent、meeting は別 reducer です。

### Pinia と composables

Pinia は複数 page で共有または永続化する state、composable は request flow、socket lifetime、browser API、再利用可能な local process です。`use-chat-stream` と `use-trajectory-stream` はこの層に置き、component は template と local display state を持ちます。`mitt` は一回限りの UI event 用で、stream state の代わりではありません。

## Cache、永続化、i18n

`composables/db.ts` は Dexie の IndexedDB を管理し、message、character、background、subagent run、browser visit、command history を保存します。history は cache-first で、既存 turn を表示して不足 page を取得します。新しい table は Dexie migration と bounded batch write を用意してください。

Pinia の永続化先は既定で localStorage です。panel width や active tab のような小さな設定だけを保存し、socket、巨大な message list、temporary frame は保存しません。辞書は `app/i18n/locales/{zh,en,ja,ko}.json` で、key、placeholder、namespace を四言語で一致させます。`pnpm check:i18n` を実行してください。

## テストと品質 gate

| 目的 | command | 対象 |
| :--- | :--- | :--- |
| type | `pnpm typecheck` | props、emit、return、protocol type |
| unit | `pnpm test:unit` | utility、store、composable、reducer |
| integration | `pnpm test:integration` | SFC、page orchestration、mock backend |
| FSM | `pnpm test:fsm` | transition、lifecycle、recovery |
| scenario | `pnpm test:scenario` | multi-step interaction |
| recovery | `pnpm test:recovery` | disconnect、refresh、reconnect |
| dependency | `pnpm run dpdm` | `app` の circular import |
| package | `pnpm test:e2e:packaged -- --app <path>` | Tauri WebDriver flow |

stream の変更には reducer または integration test、layout の変更には size、collapse/expand、KeepAlive test を追加します。i18n は `check:i18n` を必ず実行します。

## frontend 最適化 workflow

1. bottleneck を rendering、reactivity、network、cache、bundle、IPC に分類します。
2. Performance/Network、Vue Devtools、client log で baseline を記録します。
3. state owner が component、Pinia、Dexie、WebSocket reducer のどれか確認します。
4. message list、tool card、right panel は repeated render、広すぎる reactive dependency、virtualization 不足、deep copy を確認します。
5. stream は duplicate reduction、reconnect listener、navigation 後の socket cleanup を確認します。
6. build は dynamic import、third-party entry、`nuxt.config.ts`、Tauri output を確認します。
7. focused test、`typecheck`、`dpdm`、recovery/FSM、i18n/document gate を実行します。

変更の推奨境界は protocol type → composable/store → page component → integration test です。Python API も変える場合は backend HTTP/WS test を追加します。

## 主要ファイル索引

| 観点 | file |
| :--- | :--- |
| Nuxt と theme | `client/nuxt.config.ts` |
| entry | `client/app/app.vue`、`client/app/layouts/default.vue` |
| workspace shell | `client/app/pages/home/index.vue` |
| session page | `client/app/pages/home/index/[sid].vue` |
| request と bridge | `client/app/composables/requestApi.ts`、`client/app/composables/bridge.ts`、`client/app/composables/ws.ts` |
| local cache | `client/app/composables/db.ts`、`client/app/composables/messages.ts` |
| three-column layout | `client/app/common/layout.ts`、`client/app/common/floating-window.ts`、`client/app/stores/sidebar-width.ts`、`client/app/stores/right-sidebar.ts` |
| shared state | `client/app/stores/` |
| protocol type | `client/app/types/backend/` |
| frontend test | `client/app/**/__tests__/`、`client/app/pages/**/__tests__/` |
| 詳細規約 | `AGENTS/frontend.md`、`client/README.md` |

## ワークスペースと読み込み

`/home` からプリセットを選ぶか、操作、最近の会話、スキルを検索します。会話を開くとコマンドパレットから関連パネルにも移動できます。メニューでライト、ダーク、システムを選べます。狭い画面では矢印で編集画面から会話に戻ります。幅が 760 px 未満の場合はナビゲーションを全面に表示します。最大化しても会話のインスタンスは変わりません。

配色は `client/app/assets/css/workbench.css` と PrimeVue の `WorkbenchPreset` で管理します。`/icons` で SVG を確認できます。専門家、チーム、会議のデモ表示はデータの取得元に従います。タスクボードは現在の会話を参照します。

Chrome と Node 24 を用意し、`client` で `pnpm build` の後に `node scripts/workbench-probe.mjs sample 3` を実行します。標準のローカル API、模擬履歴 2 件、模擬 WebSocket イベントを使います。結果は `temp/redesign/sample` に保存されます。独自の API 接続先では実行しないでください。

