# 🐞 Debug Loop: Browser Capture & Retained LSP Library Diagnostics

**English** · [中文](README.zh.md) · [한국어](README.ko.md) · [日本語](README.ja.md)

> The browser loop is active: it records what the page actually did (console, uncaught exceptions, failed requests) so a reload can be diagnosed instead of guessed. The LSP edit-time loop is no longer wired into the agent runtime: `write_file`/`patch_file` do not call `lsp_sync`, the `lsp_diagnostics` reminder source and write-time LSP formatting were removed, and CodeIntel/LSP tools are not injected. The LSP modules below remain library code for direct tests and retained library tools.

**Source of truth:** `server/service/browser_manager/_debug_capture.py` (`_BrowserDebugCaptureMixin`), `agent/tools/browser/tools/browser_console.py`, `agent/tools/browser/tools/browser_network.py`, `agent/tools/browser/tools/browser_merged.py`, `agent/tools/code_intel/lsp/client.py`, `agent/tools/code_intel/lsp/manager.py`, `agent/tools/code_intel/lsp/diagnostics.py`, `agent/tools/pub_base/lsp_sync.py`, `agent/tools/pub_base/regression_gate.py`, `config/features/infra_side/browser_agent.py`, `config/features/agent_side/lsp.py`.

## 🌐 Browser console & network capture

With the opt-in browser enabled, each ordinary page also enables `Runtime.enable`, `Network.enable` and `Log.enable`. The manager buffers:

| Event | Buffered as | Notes |
| :--- | :--- | :--- |
| `Runtime.consoleAPICalled` | level + readable argument text | `RemoteObject` value / description / preview |
| `Runtime.exceptionThrown` | error + up to 10 stack frames | line/column are 1-based in the buffer |
| `Log.entryAdded` | browser log entry | `warning` is normalized to `warn` |
| `Network.responseReceived` | status >= 400 only | url / status / type / mime type |
| `Network.loadingFailed` | failure + error text | url resolved through `requestWillBeSent` |

Headers, cookies and bodies are never read. Each page keeps at most `debug_buffer_max` (200) entries per buffer; a main-frame `Page.frameNavigated` and every explicit navigate / back / forward clear them.

The model reads them through the merged tool: `browser(action="console", level="error")` returns console output plus uncaught exceptions, `browser(action="network", min_status=400, include_failures=true)` returns failed requests. `SHERRY_BROWSER_DEBUG_CAPTURE=0` disables the domains entirely; both actions then answer a disabled notice instead of pretending the page was quiet.

## 🧠 Retained LSP library (not wired to the agent runtime)

The old `lsp_diagnostics` opened a file once and then read the server's cache: after an edit the server still held the previous text. The retained library still contains the pieces that closed that gap:

1. **Edit-sync helper.** `LSPClient.sync_document` sends `textDocument/didOpen` (first sight) or `didChange` with the FULL text plus `didSave`, and `agent/tools/pub_base/lsp_sync.py` pushes only to an ALREADY-ACQUIRED server (`LspServerManager.peek`) while its debounced auto-diagnostics helper can append `kind="lsp_diagnostics"` evidence rows. `write_file` and `patch_file` no longer call it; only retained library tools (`lsp_format`, direct-file `ast_grep_rewrite`) and tests do. Identical content is a no-op.
2. **Fresh diagnostics.** The library-only `lsp_diagnostics` refreshes the server from disk and waits for a publish generation NEWER than the one it observed (`diagnostics_generation` / `wait_diagnostics_since`). If the file did not change and a cache exists, it answers immediately instead of waiting on a republish that will not come.
3. **Diagnostic registry.** `agent/tools/code_intel/lsp/diagnostics.py` aggregates `publishDiagnostics` per file and can track delivery per session for tests. The `lsp_diagnostics` reminder source was removed from the reminder catalogue, so nothing is injected into agent turns.
4. **Finish evidence replay.** Any `kind="lsp_diagnostics"` rows written by the retained helper (or directly by tests) are still replayed by `taskflow(action="finish")`'s regression gate through the LSP client, not the shell allowlist: pass → `unmark`, fail → `broken`, no server/timeout → skipped.

The ninth LSP tool is `lsp_hover` (`textDocument/hover`, MarkupContent flattened to text); it is not injected. Robustness: a crashed server is restarted at most `lsp_max_restarts` (3) times before the library tools degrade to tree-sitter / grep, and a `-32801` ContentModified answer is retried with 500/1000/2000 ms backoff.

## ⚙️ Configuration

| Env var | Default | Effect |
| :--- | :--- | :--- |
| `SHERRY_BROWSER_DEBUG_CAPTURE` | 1 | enable console/network/log domains |
| `AUTO_DIAGNOSTICS_ENABLED` | 1 | retained helper writes auto-diagnostics evidence rows |
| `AUTO_DIAGNOSTICS_MAX_FILES` | 20 | recent files auto-checked per session by the retained helper |
| `AUTO_DIAGNOSTICS_TIMEOUT_S` | 5 | one background diagnostics pass |
| `AUTO_DIAGNOSTICS_DEBOUNCE_S` | 0.4 | coalesce rapid edits |
| `LSP_MAX_RESTARTS` | 3 | crash restarts before degrading |
| `LSP_CONTENT_MODIFIED_MAX_RETRIES` | 3 | `-32801` retries |
| `LSP_CONTENT_MODIFIED_BACKOFF_S` | 0.5 | first backoff (doubles) |

## 🧪 Tests

- `tests/server/service/test_browser_debug_capture.py` — event shapes, failure-only network filtering, ring caps, navigation clears, disabled switch.
- `tests/agent/tools/test_browser_tools.py` — `console` / `network` actions, formatting and the disabled notice.
- `tests/agent/tools/code_intel/lsp/test_edit_sync.py` — didOpen/didChange/didSave, idempotent sync, publish generations, ContentModified retry.
- `tests/agent/tools/code_intel/lsp/test_diagnostics_registry.py` — per-session delivery, change detection, root scoping, caps.
- `tests/agent/tools/pub_base/test_lsp_sync.py` — edit sync, debounced evidence rows, fail-open.
- `tests/agent/tools/pub_base/test_regression_gate.py` — LSP row replay (pass → unmark, fail → broken, skip on no server).

## ⚠️ Limits

- Console/network capture is per page and dies with it; a full reload clears the buffers by design (the diagnosis is "what happened since this load").
- Diagnostics are no longer injected into agent turns; the retained library `lsp_diagnostics` tool returns errors and warnings on demand and is not exposed to agents.
- The retained auto-diagnostics helper runs only when a server is already acquired; `write_file`/`patch_file` no longer trigger it.
- Retained library tools are not injected; `ast_grep_rewrite` syncs only direct file arguments, and a directory apply does not report which files it touched.
