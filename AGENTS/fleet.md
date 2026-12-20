# Fleet & Packaging

Part of [AGENTS.md](../AGENTS.md) index.

Multi-tenant Ingress + cell managers and the packaged Tauri desktop app.

## Fleet (`fleet/`) — process and container backends

One Sherry process per tenant; several accounts may share it. `python -m fleet serve` is the Ingress
(`SHERRY_INGRESS_PORT`, default 8081); it owns the browser session, the central
`fleet.db` (`users`/`refresh_tokens`/`cells`/`cell_processes`) and every cell
process. Cells bind 127.0.0.1 only and receive a per-cell
`SHERRY_GATEWAY_TOKEN`; the Ingress strips the browser's cookie/origin and adds
that token on every proxied request (and a loopback `/auth/ws-ticket` for
sockets), so a cell's `/auth/token` never reaches the browser. The SPA's
`/auth/*` contract is served by the Ingress: `status` carries the four
cell-shaped flags plus `username_required`, login takes `{username,password}`
and returns `expires_in`, `/auth/me` heals an expired access cookie from the
refresh cookie, and `/auth/account` changes a password while enable/disable
stays administrator-only. Failed logins are limited per `(client, username)`;
`SHERRY_INGRESS_TLS_CERT`/`_KEY` make the Ingress terminate TLS and mark the
cookies `Secure`.

Users are many-to-many with tenants through `user_tenants(user_id, tenant_id,
role, is_default)`; `users.tenant_id` stays as the legacy/default column. Two
accounts on one tenant share that cell's sessions, memory, skills and project
directory (the openclaw trust-domain model) while their credentials remain
independent; one account may belong to several cells. `init()` rebuilds a
legacy `users` table whose `tenant_id` was `UNIQUE` once, then backfills the
memberships. Login selects the default membership and sets the HttpOnly
`sherry_tenant` cookie beside the auth cookies; `GET /auth/tenants` lists every
membership with `role`/`is_default`/`cell_status`, `POST /auth/tenant` validates
the requested id against the live table and rewrites the cookie, and the proxy
plus WebSocket router re-check the membership on every request (a revoked cell
stops working immediately; a stale cookie falls back to the default). A user
with no membership gets `no_tenant`. Admin CLI: `user-tenant-add`,
`user-tenants`, `user-tenant-remove`; the web shell's `TenantSwitcher` appears
only above one membership and reloads the SPA after a switch.

Cells: `create` builds `<fleet_root>/<tenant>/{workspace,logs,sherry.jsonc}` and
allocates 20100-20299 under an in-process lock plus a fleet-root `flock` (the
pick→register window is a race otherwise); `start` spawns detached with
`SHERRY_HOME`/`SHERRY_TENANT`/`SHERRY_PROJECT_DIR`/`API_PORT`/`PUBLIC_BASE_URL`, waits for
`/health`, and applies `SHERRY_FLEET_CELL_MEMORY_MB`/`_NOFILE` through an
`exec` ulimit wrapper (CPU quota stays a cgroup/systemd concern). `stop` only
signals a PID whose environ still names the cell's `SHERRY_HOME` and reaps it;
the Ingress's supervision loop restarts a running cell whose process vanished
or whose `/health` failed three consecutive probes.
Logs copy-truncate at `SHERRY_FLEET_LOG_MAX_BYTES` (safe for the running
O_APPEND fd) on start and on every supervisor tick. `backup` uses
`sqlite3.Connection.backup()` per DB and skips `logs/`+WAL; `restore` stages
the tree and keeps the previous one as `.pre-restore`; `backup-db` covers
`fleet.db`. The SPA fallback serves `200.html`/`index.html` for every
HTML navigation (`/login` included — the shell is public and holds no data)
while API requests stay gated; a browser-supplied `token`/`ticket` header or WS
query is stripped before the Ingress injects its own.

Shared daemons: `python -m fleet daemons-start` owns the host's single
embed/reranker/local-chat/vision processes under `<fleet_root>/daemons`; cells
run with `SHERRY_DAEMON_CLIENT_ONLY=1` and `SHERRY_DAEMON_HOME` so they connect
but never spawn or atexit-kill one. Local-chat/vision need explicit
`SHERRY_FLEET_AUXILIARY_MODEL_PATH` / `SHERRY_FLEET_VISION_MODEL_PATH` (+
`_MMPROJ_PATH`) and get `SHERRY_LOCAL_LLM_DAEMON_PORT` from their spec.

**Container backend** (`fleet/container.py` + `fleet/container_manager.py`;
`create --backend container --image <tag>`): the same tenant tree and Ingress
route, wrapped in one Docker/Podman container per tenant — `--init`,
`--cap-drop=ALL`, `--security-opt no-new-privileges`, `--memory`/`--cpus`/
`--pids-limit` from `SHERRY_FLEET_CONTAINER_MEMORY`/`_CPUS`/`_PIDS`,
`--volume <cell>:/app/data`, `--add-host host.docker.internal:host-gateway`, and
`sherry.fleet.{managed,tenant,attempt,image}` labels. The inputs ride a 0600 env
file (`SHERRY_HOME=/app/data`, `SHERRY_TENANT=<tenant_id>`, `API_PORT`, the gateway token,
`SHERRY_AUTH_ENABLED=false`, `PUBLIC_BASE_URL`, `LOCAL_DAEMON_HOST`) that is
deleted as soon as `create` consumes it. `cells.runtime/image/container_name`
(added by an in-place `ALTER TABLE` migration) decide which manager a later
command uses, and every lifecycle command resolves the backend from that column
instead of asking again. Readiness is `/health` PLUS the attempt label, so a
container the engine restarted under an old attempt cannot answer for the new
one. `SHERRY_FLEET_CONTAINER_NETWORK=publish` (the Linux/macOS default) gives
each tenant its own bridge and a `127.0.0.1:<port>` binding; `host` shares the
runtime's namespace and is what `auto` picks on a Windows host, because the
WSL2 kernel ships without nftables and netavark cannot apply the publish rules.
A cell that restores an ENABLED login would answer 401 to every Ingress request
(the peer is the bridge gateway, not loopback), so `start` checks
`/auth/status` and flips `auth_settings.enabled` at rest in the cell's
`src/data/auth.db` (the 2 s state cache is given time to expire), failing loudly
when the login survives. `upgrade` recreates against the same data tree and
rolls back to the previous image when the new one fails its probe; `doctor`
audits existence/state, the capability drop (podman reports the expanded set,
docker reports `ALL` — the check is the engine-invariant core subset),
`no-new-privileges`, the three limits, the labels, the publish binding or host
mode, a single-container network, the 0700 data directory and `/health`.

Docs: `wiki/fleet/` (four languages). Tests: `tests/fleet/` (store, ingress,
manager, daemons, TLS, a real spawned-cell end-to-end, a recording fake runtime
for the container backend, and an opt-in real-engine `create` smoke test gated
by `SHERRY_FLEET_CONTAINER_E2E=1`).

## Packaged Desktop App (Tauri) (`client/src-tauri/`)

A release is ONE UNIFIED installer (packing-plan, Electron-style): `pnpm tauri
build` (client/) bundles the static SPA, the Rust shell AND the CPU backend tree
(`bundle.resources = ["sherry-backend/"]`, built by `packaging/build_backend.py`
on the same runner immediately before the bundle) — first launch runs with zero
downloads. There is no separate backend archive and no first-run backend
download fallback. `packaging/build_cuda_pack.py` still produces the optional
Linux-only CUDA pack asset the user opts into from the model settings tab.
`.github/workflows/desktop-build.yml` builds the unified installer on
ubuntu/windows/macos (artifacts for a push to `main`, a GitHub Release for a
`v*` tag); each matrix leg builds its own backend inside the Tauri job.

Versioning: bump once on `dev` (`cd client && pnpm version:set X.Y.Z`); `main` is
a squash snapshot and is never bumped. A release takes its version from the tag:
`desktop-build.yml` verifies the tag matches the committed version and stamps it
into `tauri.conf.json` / `Cargo.toml` / `Cargo.lock` before building, so a tag
without the matching `dev` bump fails. See `VERSIONING.md`.

Release hygiene is a build gate: `packaging/check_release.py` rejects the repo's
`tests/`, `evals/` and `wiki/` trees (plus frontend `*.test.*` / `*.spec.*`
files) in BOTH halves, and `build_backend.py` runs the backend half itself after
freezing. `.dockerignore` applies the same boundary
to the server image. The wiki/wiki trees are also outside the pre-commit hooks
and the code CI jobs (docs parity/link gates run in their own job); see
`.github/workflows/ci.yml`.

- **Frontend**: `nuxt generate` (`pnpm build:desktop`) writes `.output/public`
  — the `frontendDist` a bundled app can serve from disk (the `nuxt build`
  output needs a Nitro server and is NOT it).
- **Backend build**: `packaging/build_backend.py` runs PyInstaller **onedir**
  into `client/src-tauri/sherry-backend/` (per-OS; PyInstaller cannot
  cross-compile) and writes the `VERSION` marker (the `tauri.conf.json` version —
  what `package_info()` reports and the value the shell compares). The entry
  (`packaging/backend_entry.py`) imports `server.__main__` STATICALLY and calls
  its `main()` — a `runpy.run_module` is invisible to the freezer, which is how
  the first build shipped without the `server` package at all. The Linux matrix
  leg swaps PyPI's CUDA-pulling `torch` for PyTorch's CPU-only wheel (~5 GiB
  saved — the difference between fitting the release asset cap and not);
  macOS/Windows wheels are already CPU-only.
- **Which backend runs**: only the BUNDLED tree. `services/backend_bundle.rs`
  requires `resource_dir()/sherry-backend/sherry-backend` AND a `VERSION` equal
  to this build's before the shell spawns it; a missing or mismatched tree is
  logged as a broken install and there is no runtime download UI or fallback.
  A dev build (`pnpm tauri dev`, a plain `cargo build`) neither ships nor starts
  a frozen backend, and spawns `python -m server` from the checkout when
  `EMA_AUTO_START_BACKEND` asks for it.
- **Window lifecycle**: the notification-area entry sets its icon from
  `app.default_window_icon()` (tauri.conf.json's `icon` array only feeds the
  window / executable; the packaged tree ships no `icons/` folder). The main
  window's close button never ends the process by default: the Rust
  `CloseRequested` handler calls `api.prevent_close()`, bumps `CLOSE_TICKET`,
  emits `close-requested` and hides the window after 1.5 s ONLY if the frontend
  has not `close_ack`ed (the ack runs as soon as its listener fires, BEFORE the
  prompt, so the fallback cannot hide an open dialog). `CloseToTrayDialog`
  applies the remembered `closeAction` app flag — `tray` hides, `exit` calls
  `quit_app` (sets `EXPLICIT_QUIT`, lets the close through; the `RunEvent::Exit`
  hook stops the backend), anything else prompts with a "don't ask again"
  checkbox. The same flag is editable under System Config → Desktop
  (`DesktopSettingsSection.vue`, appended LAST — the panel's footer guard is
  keyed by tab index, so tab 7 joins the exclusion list). The frontend's
  `getCurrentWindow().hide()` is an IPC command, so
  `capabilities/default.json` explicitly grants `core:window:allow-hide`;
  `core:default` alone only covers read-only window introspection and left the
  X button doing nothing on a tray action.
- **First-run files**: the writable home seeds `sherry.jsonc` / `.models` /
  `.network` / `.env` at import (`config/_home.py` resolves `--sherry-home`,
  then `SHERRY_HOME`, then the code root for all four consumers). Shipped
  TEMPLATES are located through `resolve_code_root()`: PyInstaller onedir puts
  them under `sys._MEIPASS` (`_internal`), not under a frozen module's synthetic
  `__file__`; a missing template now logs a warning instead of silently
  skipping the seed. The read handlers answer a structured 503 when a file is
  missing/unreadable and the sherry WRITE path re-seeds before saving (a
  first-run App Config save used to 500). The workspace roots are created on
  the WRITE path too — `FileStore.write_files` runs the store's pre-read hook
  and `_write_one` mkdirs its parent — so the packaged app's first persona
  write cannot fail with `FileNotFoundError` (which the onboarding/preset
  dialogs then rendered as `[object Object]`; both now use `describeError`,
  which prefers a Tauri error object's `message`/`code` over `String(obj)`).
- **Frozen channel dependencies**: a PyInstaller process has no venv and cannot
  run `uv pip install`; `channels/deps.install_requirements` and
  `channels/registry._ensure_deps` short-circuit in frozen mode, and
  `plugins/channels/qq` treats the SDK as bundled (`botpy` is in
  `packaging/build_backend.py::COLLECT_ALL` and in the project dependencies).
  A build that nevertheless omits it logs one INFO (“QQ channel disabled in
  packaged build”), not a per-start install storm.
- **HTTP client-input boundary**: the desktop route probe found five handlers
  leaking deliberate client errors into the generic 500 funnel. `GET /media`
  (missing/unsafe parameters, missing file), `GET /get_history_by_turn_page`
  (missing/non-integer page fields), `GET /get_pending_interrupt` (missing
  session), `DELETE /sessions` (missing JSON/body/session) and
  `DELETE /memory/entries/:entry_id` (non-integer id) now answer the shared
  `bad_request`/`not_found` responses (400/404) instead of 500.
- **Optional CUDA pack** (Linux only): `services/cuda_detect.rs` probes
  `nvidia-smi` / the kernel-module record and gates the model settings tab's
  card (`cuda_support` command; `CudaPackCard.vue` + `use-cuda-pack.ts` +
  four-locale `config.cuda.*` copy). The opt-in download
  (`cuda_pack_downloader.rs`, events `cuda-pack-download-*`) resumes via HTTP
  Range (206 continues, 200 restarts, 416 resets an over-long tmp), installs
  into `<app_home>/sherry-cuda-pack/` with the same staging + swap, and its
  `VERSION` records the backend version it was built from (one pipeline builds
  both — a matching backend version transitively pins the torch ABI). At every
  packaged start the process manager re-checks pack vs backend versions and, on
  a match, joins the pack's `*.so` directories to the loader via
  `ld-linux --library-path` (probed loader path, NOT `LD_LIBRARY_PATH`); the
  `restart_backend` command makes a fresh download take effect (torch resolves
  the CUDA libraries at import). A pack never touches the env, and an
  uninstall falls back to CPU on the next start.
- **Never symlink the backend tree**: `tauri-build`'s build-time resource copy
  (the `bundle.resources` entry the unified installer restored) uses
  `std::fs::copy`, which truncates the destination before reading the source —
  a `target/release/sherry-backend` symlink pointing back at the source made
  that copy empty every file (observed: 7,634 zero-byte files in one build).
  `packaging/build_backend.py` removes a leftover symlink of that name before
  building, which is what makes the resource entry safe again.
- **The app home is the writable root** (`config/path.py`): the shell passes
  `--sherry-home <OS app-data dir>` on the backend's command line (the
  `SHERRY_HOME` env var remains a transitional fallback), and every writable
  path derives from it — `src/`,
  `workspace/` (sessions, memory), `temp/`, `logs/`, `models/`, `.codeintel/`,
  `.env`, `.models` / `.network` (gitignored; seeded from their templates),
  `sherry.jsonc`, and the WRITABLE half of the skills tree
  (`USER_SKILLS_DIR`, i.e. `auto/` + `plugins/`, with the loader scanning both
  it and the shipped `skills/builtin`). The backend's writable data lives there;
  the bundled code tree stays read-only and is replaced by updates. Unset (a
  checkout, a server, CI) every
  path stays exactly where it was, so nothing changes for existing installs; a
  first run seeds `.env` (from the tracked file) / `.models` / `.network` (from
  their `.example` templates) and `sherry.jsonc`. Locations
  reported to the UI keep the CHECKOUT shape (`./skills/auto/…`) whichever home
  they live in (`app_relative` / `resolve_app_path` map between the two).
- **First run without a model**: the boot's 200K token gate aborts a SERVER,
  but the packaged shell passes the bare `--sherry-desktop` flag (packaged
  only; `SHERRY_DESKTOP=1` is the transitional env fallback), which lets an
  UNCONFIGURED desktop app serve anyway, so the window can open and Model Config
  can write the files; a CONFIGURED-but-invalid value still aborts. The
  backend must be restarted (relaunch the app) after configuring — the runtime
  reads the file at boot.
