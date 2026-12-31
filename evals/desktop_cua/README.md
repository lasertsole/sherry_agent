# Desktop CUA

Capability evaluation for the product `desktop` tool: a host-mode suite that
launches one app per task, drives the real main agent for one turn, and judges
the final artifact/accessibility/window state with a fail-closed verifier.

## Schema

Each task record (JSON array, JSONL, or `{"tasks": [...]}`) has:

- `task_id`, `group` (`observe` / `text_form` / `navigation` / `end_to_end`),
  `app`, `instruction`
- `setup`: `launch` command (placeholders `{python}`, `{workspace}`),
  optional `seed_files`, optional `ready_file`
- `verifier`: `kind` in `artifact` / `check_state` / `window_title`
- `backend_requirement`: `semantic` or `pixel_ok`
- `timeout_s`, optional `notes`

The built-in 16 tasks drive bundled fixtures: pixel tasks use the Tk app
(`evals/desktop_cua/fixture_app.py`), while semantic tasks select a
platform-native accessibility fixture: Linux `fixture_gtk.py` (GTK3/AT-SPI),
Windows `fixture_win32.py` (native Win32 controls for UIA), macOS
`fixture_macos.py` (Tk/Aqua for AX). Dry-run and local smoke need no
third-party apps. Pass a dataset under
`DESKTOP_CUA_DATA_DIR` / `SHERRY_EVAL_DATA_ROOT/desktop_cua` /
`evals/results/desktop_cua/data/` to evaluate real native apps.

## Verifiers

- `artifact` (highest reliability): path (with `{workspace}`), optional regex
  `pattern` / `content_contains` / `content_equals`
- `check_state`: `get_state` text (`state_contains`, `min_elements`) or an
  indexed `check_state` target; requires a semantic backend
- `window_title`: `list_windows(app)` contains `title_contains`

Unknown verifier kinds fail validation; semantic tasks on a pixel-only host are
reported as `unjudged`, never as passes.

## Environment and run

Local disposable Xvfb + openbox smoke test (pixel backend; no API key):

```bash
uv run --no-sync python scripts/dev/desktop_cua_env.py smoke
```

Dry-run (schema + environment, no desktop/model side effects):

```bash
uv run --no-sync python evals/evals.py desktop_cua --dry-run
uv run --no-sync python evals/evals.py desktop_cua --tasks desktop-type-save,desktop-scroll-note
uv run --no-sync python evals/evals.py desktop_cua --backend pixel --timeout 600
```

The host run sets `SHERRY_DESKTOP_AGENT_ENABLED=1` and
`SHERRY_DESKTOP_REQUIRE_APPROVAL=0`; every report records
`approval_disabled=true`. Run only on a disposable VM/desktop with no personal
windows or credentials. The report includes `backend`, `approval_disabled`,
per-task `tool_names`, `screenshot_refs`, `status`, `failure_kind`, and
`aggregate.n_of_m` with `unjudged` listed separately.

## Isolation

`--backend` pins `SHERRY_DESKTOP_BACKEND` (`pixel`, `linux`, `win32`,
`darwin`). The suite uses `EvalSandbox` for workspace/persistence isolation and
runs launchers in their own process group; task cleanup terminates the launched
app. On Linux without `pyatspi`, the pixel backend supports screenshots,
coordinates, keyboard, list_windows, and focus_app through X11; semantic tasks
stay unjudged until the AT-SPI semantic environment below is present. Pixel tasks need a vision-capable main model (screenshots are
native image content) or a semantic backend; a text-only model cannot inspect
screenshot-only state reliably. DeepSeek's client stringifies `role=tool` list
content, so `ReasoningDeepSeekChat` lifts tool `image_url` blocks into a
trailing multimodal `user` message; `deepseek/deepseek-flash` is declared vision
capable in the model capability catalog.

## Semantic accessibility by platform

Semantic tasks launch the fixture selected by `semantic_fixture_module()`:
`fixture_gtk.py` on Linux, `fixture_win32.py` on Windows, and
`fixture_macos.py` on macOS. The pixel tasks always use the portable Tk
`fixture_app.py`. Linux GTK exposes an AT-SPI tree; Windows uses UIA controls;
macOS uses the AX tree (with a window-title fallback in `MacBackend` for
script/Tk fixtures). A local Ubuntu environment needs the AT-SPI packages plus
PyGObject in the uv Python 3.13 venv and a session bus:

```bash
sudo apt-get install -y at-spi2-core gir1.2-atspi-2.0 python3-gi python3-pyatspi \
  libatk-adaptor libgirepository-2.0-dev libgirepository1.0-dev gobject-introspection \
  libglib2.0-dev libffi-dev libcairo2-dev libxcb1-dev libx11-dev libmount-dev libblkid-dev
CPATH=/usr/include/$(dpkg-architecture -qDEB_HOST_MULTIARCH) \
  uv pip install --python .venv/bin/python PyGObject
# Run the semantic smoke (re-execs under dbus-run-session itself)
uv run --no-sync python scripts/dev/desktop_cua_env.py smoke-semantic --display :117
# Host eval: unset NO_AT_BRIDGE and start under a fresh session bus
dbus-run-session -- bash -c 'unset NO_AT_BRIDGE; DISPLAY=:118 uv run --no-sync python evals/evals.py desktop_cua --tasks desktop-observe-state'
```

`pyatspi` is Debian/Ubuntu's pure-Python package in
`/usr/lib/python3/dist-packages`; the backend appends that path only when
`pyatspi` is missing, while `gi` comes from PyGObject installed in the venv.
`evals/desktop_cua/suite.py::environment_info()` reports `gi`, `pyatspi`,
`dbus_session`, `no_at_bridge`, and `semantic_ready` for preflight.

## Host runner controls

On Linux, `scripts/dev/desktop_cua_env.py` starts Xvfb + a minimal openbox
configuration with an empty root menu and no launcher keybindings, so the model
cannot escape the task fixture through a file manager or terminal. The built-in
`desktop-e2e-two-window` task only describes the state change (no "verify the
saved file"); the harness verifier owns completion. Windows/macOS runs still
need an isolated user session or disposable VM.

The host runner narrows the model-visible tool face to `desktop` through an
eval-only middleware (required product scaffolding stays registered so the
agent build's tool-scaffolding assertion still passes), enables
`SHERRY_DESKTOP_AUTO_SCREENSHOT=1` (state-changing desktop actions return a
fresh screenshot), and reports `allowed_tools` / `auto_screenshot` in the
report. The prompt tells the model the active backend
(semantic vs pixel-only coordinate mode) and not to use terminal/file tools to
verify. Each task's `tokens` include an estimated `cost_usd` from the pricing
table (`cost_basis="list_price_estimate"`, cache-read/write tokens priced
separately), and the report includes `token_summary`. Traces emit `tool_call`
and transcript-derived `tool_result` events (`tool_call_id`, status, error,
blocked, clipped reason); task rows add `tool_errors` / `tool_blocked` counts.
Per-task backend selection applies when no `--backend` is pinned: `pixel_ok`
tasks use the pixel backend, semantic tasks use the platform accessibility
backend when available.
