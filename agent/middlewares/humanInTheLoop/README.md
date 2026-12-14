# Human-In-The-Loop (HITL) Middleware

[**English**](README.md) · [**中文**](README.zh.md) · [**한국어**](README.ko.md) · [**日本語**](README.ja.md)

A comprehensive human-in-the-loop middleware for the Sherry agent pipeline. Provides layered approval gates for command execution (hardline/dangerous), file writes, MCP tool calls, destructive slash commands, and peer pairing — all managed through a single middleware hook.

---

## Table of Contents

- [Architecture Overview](#architecture-overview)
- [Layer Reference](#layer-reference)
  - [1. Hardline & Dangerous Detection](#1-hardline--dangerous-detection)
  - [2. Write Approval Gate](#2-write-approval-gate)
  - [3. Interrupt Manager](#3-interrupt-manager)
  - [4. MCP Elicitation Consent](#4-mcp-elicitation-consent)
  - [5. Kanban Triage](#5-kanban-triage)
  - [6. Smart Approval](#6-smart-approval)
  - [7. Pairing Store](#7-pairing-store)
  - [8. Slash Confirm](#8-slash-confirm)
- [Middleware Hooks](#middleware-hooks)
- [Configuration](#configuration)
- [Approval Hook System](#approval-hook-system)
- [Persistent Tool Approvals](#persistent-tool-approvals)
- [File Layout](#file-layout)

---

## Architecture Overview

The HITL middleware is composed of seven independent sub-gates, orchestrated by the `HumanInTheLoop` middleware class:

```
HumanInTheLoop
├── ApprovalPipeline      (approval.py — layered command approval)
│   ├── detect_hardline_command()
│   ├── detect_dangerous_command()
│   └── smart_approve()
├── WriteApprovalGate     (gates.py — file/memory write gating)
├── InterruptManager      (gates.py — per-session interrupt flags)
├── MCPElicitationConsent (gates.py — MCP server consent)
├── KanbanTriage          (gates.py — task failure triage)
├── PairingStore          (gates.py — platform user approval)
└── SlashConfirm          (gates.py — destructive slash confirmation)
```

Each gate is independently instantiable and testable. The `HumanInTheLoop` middleware wires them together and exposes them via the standard `AgentMiddleware` lifecycle hooks (`after_model`, `wrap_tool_call`, `awrap_tool_call`, `abefore_agent`).

---

## Layer Reference

### 1. Hardline & Dangerous Detection

**File:** `detection.py`

Two static pattern-matchers that classify commands without side effects:

| Function | Purpose |
|---|---|
| `detect_hardline_command(cmd)` | Checks against `HARDLINE_PATTERNS` — commands **denied outright** (no card, no approval, no bypass in any access mode): `rm -rf` on an absolute path or with `--no-preserve-root`, `mkfs`, `dd if=… of=/dev/…`, `shutdown` / `reboot`, fork bombs, `chmod -R 777 /`, `> /dev/sdX`, `sysctl -w`, `iptables -F` |
| `detect_dangerous_command(cmd)` | Checks against `DANGEROUS_PATTERNS` — commands with high destructive potential (`DROP TABLE`, `shutdown`, `rm`, force pushes) |

Both return the first matching pattern (string) or `None`.

### 2. Write Approval Gate

**File:** `gates.py` — class `WriteApprovalGate`

Manages pending write operations to file or memory targets. Each write is tracked by a unique ID and stored for approval/rejection:

| Method | Description |
|---|---|
| `request_write(target, content, session_id)` | Submit a write for approval. Returns `ApprovalResult` with a tracked `write_id`. |
| `approve_write(session_id, write_id)` | Approve a pending write. |
| `reject_write(session_id, write_id)` | Reject a pending write. |
| `get_pending_writes(session_id, target)` | List pending writes, optionally filtered by target type. |

### 3. Interrupt Manager

**File:** `gates.py` — class `InterruptManager`

Per-session boolean flags that gate tool execution mid-flight:

| Method | Description |
|---|---|
| `set_interrupt(session_id, active=True)` | Set or clear the interrupt flag. |
| `is_interrupted(session_id)` | Check whether a session is interrupted. |
| `clear_interrupt(session_id)` | Clear the interrupt flag (convenience alias). |

When an interrupt is set, the `wrap_tool_call` / `awrap_tool_call` hooks return a `ToolMessage` with status `"error"` and block execution.

### 4. MCP Elicitation Consent

**File:** `gates.py` — class `MCPElicitationConsent`

For MCP (Model Context Protocol) servers that may elicit side effects:

| Method | Description |
|---|---|
| `request_consent(server_name, session_id)` | Present an interrupt to the user requesting explicit consent for MCP server interaction. |

### 5. Kanban Triage

**File:** `gates.py` — class `KanbanTriage`

Tracks task failures for kanban-style triage escalation:

| Method | Description |
|---|---|
| `report_task_failure(task_id, session_id)` | Register a task failure. Returns `TriageStatus` (`TRIAGE` once the failure count reaches the configured `kanban_recurrence_limit`, otherwise `BLOCKED`); no exception is raised. |
| `resolve_triage(task_id, session_id)` | Mark a triaged task as resolved. |

### 6. Smart Approval

**File:** `approval.py` — class `ApprovalPipeline`

Configurable approval pipeline with multiple layers:

| Level | Mechanism |
|---|---|
| **Layer 1 — Hardline Detection** | Always-blocked commands (`rm -rf`, `format`, etc.) |
| **Layer 2 — Dangerous Detection** | Flagged commands (`DROP TABLE`, `shutdown`, etc.) |
| **Layer 3 — Terminal Mode** | Delegated to approval policy for terminal commands |
| **Layer 4 — Tool Approval** | Plugin-escalated tool approval (`request_tool_approval`) |
| **Layer 5 — Session Cache** | Approved tools cached per-session to avoid repeated prompts |
| **Layer 6 — Smart Approval** | `smart_approve()` — heuristic auto-approve/auto-deny based on command content and context |
| **Layer 7 — Human Interrupt** | Fallback to `interrupt()` for user decision |

The pipeline is exposed directly for external callers:

| Method | Description |
|---|---|
| `check_command(command, session_id)` | Run hardline + dangerous detection. Returns `ApprovalResult`. |
| `check_command_with_approval(command, session_id, prompt_fn)` | Full pipeline including smart approval + human interrupt. |
| `smart_approve(command)` | Heuristic-only approval (no detection or interrupt). |
| `request_tool_approval(name, args, session_id)` | Plugin-escalated tool approval check. |
| `approve_tool_for_session(name, args, session_id)` | Cache an approved tool for the remainder of the session. |

### 7. Pairing Store

**File:** `gates.py` — class `PairingStore`

Platform-level user allowlisting:

| Method | Description |
|---|---|
| `is_user_allowed(platform, user_id)` | Check whether a user is approved on a given platform. |
| `approve_user(platform, user_id)` | Add a user to the allowlist. |
| `revoke_user(platform, user_id)` | Remove a user from the allowlist. |

### 8. Slash Confirm

**File:** `gates.py` — class `SlashConfirm`

Confirmation gate for destructive slash commands (e.g., `/reset`, `/kill`):

| Method | Description |
|---|---|
| `confirm_destructive(action, session_id)` | Present an interrupt asking the user to confirm a destructive action. Returns `ApprovalResult`. |

---

## Middleware Hooks

The `HumanInTheLoop` class integrates into the agent lifecycle via four hooks:

| Hook | Purpose |
|---|---|
| `after_model` / `aafter_model` | Intercept the LLM output. For each tool call: run command approval, write-gate checks, `interrupt_on` config checks, and plugin-escalated approval. Replaces tool calls with artificial `ToolMessage` results when blocked; if every call in the pass is blocked, the return also sets `jump_to: "model"` (`@hook_config(can_jump_to=["model"])`) so the model gets a recovery call instead of the graph ending. |
| `wrap_tool_call` | Check the interrupt flag before executing any tool. Returns an error `ToolMessage` if the session is interrupted. |
| `awrap_tool_call` | Async variant of `wrap_tool_call`. |
| `abefore_agent` / `before_agent` | Reset per-turn state (clear `turn_interrupted` flag). |

### Interrupt Flow

```
LLM output → after_model
  ├── Hardline/dangerous check (layers 1-2)
  ├── Write approval gate (memory writes only)
  ├── interrupt_on config check
  ├── Plugin tool approval (layer 4)
  └── Revised tool_calls + artificial ToolMessages

Each tool call → wrap/awrap_tool_call
  └── Interrupt flag check → block or pass
```

### External-Path Interrupt (`external_file_access`)

Not every interrupt comes from this middleware. When a file tool (`read_file`, `write_file`, `patch_file`, `search_files`, ...) resolves a path through `agent/tools/pub_base/path_utils.py::resolve_external_path()`, only a path outside `ROOT_DIR` that is not caught by the YOLO deny-list (the security floor) reaches the **sixth** gate: a tool-layer `interrupt()` that is **not** driven by `interrupted_tools` and carries its own decision set:

- `approve` — allow this file only (session-scoped, inherited by subagents);
- `approve_dir` — allow the file's entire parent directory (session-scoped prefix match, inherited by subagents);
- `yolo` — permanently allow all external paths (sets the global YOLO flag);
- `reject` — deny the access.

The access-mode switch does NOT lift this gate: only `yolo` on this card (a
persistent global flag, `external_path_yolo`) or an allowlist entry does. A
session in `full_access` still gets this card for an outside-root path.

▶️ Full details: [wiki/sandbox/isolation/README.md](../../../wiki/sandbox/isolation/README.md#5-external-file-path-gate-file-tools).

---

## Configuration

All configuration is passed through the `HITLConfig` dataclass (defined in `types.py`):

| Field | Type | Default | Description |
|---|---|---|---|
| `mode` | `ApprovalMode` | `SMART` | `SMART`, `MANUAL`, or `OFF` |
| `interrupted_tools` | `dict[str, bool \| dict]` | `{}` | Tool names gated by `interrupt_on` config. Each entry can be a boolean (default allowed decisions `["approve", "edit", "reject"]`) or a dict with `allowed_decisions` and optional `description` callable. |
| `interrupt_on` | deprecated | — | Replaced by `interrupted_tools`. |
| `write_approval_memory` | `bool` | `False` | Gate memory writes through `WriteApprovalGate`. |
| `description_prefix` | `str` | `"Action requires human approval"` | Prefix for human-readable action descriptions. |
| `kanban_recurrence_limit` | `int` | `3` | Failure count before escalation to `TriageStatus.TRIAGE`. |

### Example

```python
from agent.middlewares.humanInTheLoop import HumanInTheLoop, HITLConfig, ApprovalMode

middleware = HumanInTheLoop(
    HITLConfig(
        mode=ApprovalMode.SMART,
        interrupted_tools={
            "terminal": {"allowed_decisions": ["approve", "reject"]},
            "memory": True,
        },
        write_approval_memory=True,
        kanban_recurrence_limit=3,
    )
)
```

---

## Session Access Modes

Three session-scoped positions for how much may run unattended. They are owned by
the chat toolbar's access-mode control (`GET/PUT /sessions/access_mode`) and live
in the in-memory session state register (`runtime/session/state_keys.py`), so the
switch applies from the next tool call on.

| Mode | Flag | Behaviour |
|---|---|---|
| `confirm_all` | `hitl:session_confirm_all` | Strict: every terminal command and every file change (`write_file` / `patch_file`) asks. Ordinary commands ask too, smart approval is skipped, and the remembered first-call confirmation is ignored so the same tool asks again on every call. The hardline blocklist and the user deny rules still block outright. |
| `auto_edit` | — | Default: only dangerous or uncertain calls ask. A file change never asks — an edit is licensed by the read-before-write license, the external-path card and `PathGuard`, not by a prompt; `first_call_confirmation_enabled` can restore an ask-once reminder on top. |
| `full_access` | `hitl:session_yolo` | Bypass-all (YOLO): no approval card for this session. The hardline blocklist, the deny rules and the external-path deny list still apply. |

What `auto_edit` and `full_access` actually differ on (verified against the
pipeline):

* a **dangerous** command (`detect_dangerous_command`, e.g. a relative `rm -rf dir`) — a card in `auto_edit`, unattended in `full_access`;
* `sandbox=False` (the deliberate sandbox bypass) — a card in `auto_edit` for `terminal` and `python_repl` alike, skipped in `full_access`;
* a clawhub remote-npm command — always carded in `auto_edit`, skipped in `full_access`;
* a file edit — identical: neither asks;
* the external-path gate, the hardline blocklist and the user deny rules — identical in both: the hardline list is never lifted, and the external-path gate answers to its own persistent flag (`external_path_yolo`), never to the access mode.

The strict and bypass flags are mutually exclusive — `set_session_yolo()` and
`set_session_confirm_all()` clear each other, and `auto_edit` clears both.
Answering an approval card with `yolo` sets the flag the control reads, so that
session then reports (and switches back from) `full_access`.

---

## Approval Hook System

Register external callbacks that fire after every approval decision:

```python
def log_approval(session_id: str, result: ApprovalResult):
    print(f"[{session_id}] {result.decision}: {result.reason}")


middleware.register_approval_hook(log_approval)
```

Hooks receive the session ID and the full `ApprovalResult`. All hooks are wrapped in try/except — a failing hook never blocks the approval flow.

---

## Persistent Tool Approvals

Tool-approval decisions are persisted to a JSON file so they survive process restarts — the in-memory registers lose them. The store is operator-scoped and updated through an optimistic byte-revision CAS.

- **Store & location** — `ToolApprovalStore` (`approval_store.py`) keeps `SRC_DIR/data/approvals.json` (Sherry-owned runtime state, the same tree as the boulder pointer and the evidence ledger; `SHERRY_APPROVAL_STORE_PATH` overrides it). A missing file means "no recorded decisions"; corrupt JSON reads as empty and is replaced by the next successful write. Writes are atomic (temp file + `os.replace`) and the file is created `0600`. Only the tool name, the args hash, the verdict (`allow`/`deny`), the reason and a timestamp are stored — never raw tool arguments or secrets.
- **Byte-revision CAS** — every read captures a sha256 revision of the raw file bytes; a write only lands when the on-disk revision still matches. A losing writer re-reads and retries a bounded number of times (`max_cas_retries`, default 3) and otherwise reports failure. In-process mutations are serialized per path; cross-process writers reconcile through the CAS.
- **Operator scope** — decisions are keyed by `(operator, session, tool, args-hash)`. `operator_scope()` / `set_operator()` set the current operator through a `ContextVar`; with no authenticated transport identity, the session identity is the operator-scope equivalent. An approval made by operator A is invisible to operator B.
- **No operator → auto-deny** — when no operator is in scope (or the turn is a headless system injection: `metadata.internal` / `metadata.origin == "cron"` on the last human message), `ToolApprovalStore.evaluate()` returns an explicit auto-deny, and the gates that would otherwise `interrupt()` — configured `interrupted_tools`, dangerous terminal commands and sandbox bypasses — return an error `ToolMessage` instead of parking the graph for a human who can never answer.
- **HITL integration** — `ApprovalPipeline.request_tool_approval` / `approve_tool_for_session` / `deny_tool_for_session` read and write the store (the legacy in-memory `hitl:tool_approved:*` cache is still honored and updated, so existing sessions keep working). Approving or rejecting a configured `interrupted_tools` call records the decision, so the same call in the same session needs no re-approval after a restart; `edit` and `yolo` decisions stay one-off / session-flag scoped.

---

## File Layout

```
agent/middlewares/humanInTheLoop/
├── __init__.py        # Public exports
├── types.py           # Enums, dataclasses, config, stubs
├── approval_scope.py  # Operator ContextVar + headless-turn resolution
├── approval_store.py  # Persistent approval store (JSON + byte-revision CAS)
├── detection.py       # Hardline + dangerous pattern detection
├── approval.py        # Layered approval pipeline
├── gates.py           # Sub-gates (write, interrupt, MCP, kanban, pairing, slash)
├── core.py            # HumanInTheLoop middleware class
├── README.md          # This file (English)
└── README.zh.md       # Chinese version
```
