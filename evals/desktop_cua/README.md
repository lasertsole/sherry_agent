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

The built-in 16 tasks drive a bundled Tk fixture app
(`evals/desktop_cua/fixture_app.py`) so dry-run and local pixel smoke work
without third-party apps. Pass a dataset under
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
stay unjudged. Pixel tasks need a vision-capable main model (screenshots are
native image content) or a semantic backend; a text-only model cannot inspect
screenshot-only state reliably. DeepSeek's client stringifies `role=tool` list
content, so `ReasoningDeepSeekChat` lifts tool `image_url` blocks into a
trailing multimodal `user` message; `deepseek/deepseek-flash` is declared vision
capable in the model capability catalog.

## Host runner controls

The host runner narrows the model-visible tool face to `desktop` through an
eval-only middleware (required product scaffolding stays registered so the
agent build's tool-scaffolding assertion still passes), enables
`SHERRY_DESKTOP_AUTO_SCREENSHOT=1` (state-changing desktop actions return a
fresh screenshot), and reports `allowed_tools` / `auto_screenshot` in the
report. The prompt tells the model the active backend
(semantic vs pixel-only coordinate mode) and not to use terminal/file tools to
verify. Each task's `tokens` include an estimated `cost_usd` from the pricing
table, and the report includes `token_summary`.
