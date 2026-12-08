# Module dependency map

## Purpose

This map records the allowed import direction between the top-level Python
packages. It is derived from the import-linter contracts in `pyproject.toml`
(`[tool.importlinter]`), which are the source of truth. If a contract changes,
update this document in the same change.

Arrow convention: `A -> B` means **A is permitted to import B** (B sits lower
in the dependency graph). An edge marked `X` is explicitly forbidden by a
contract. A contract that does not mention a pair imposes no restriction; the
map describes the contract-implied structure, not a runtime import scan.

## Top-level graph

```text
                         server
                           |
              +------------+------------+
              v            v            v
            agent      superagent     config / pub / runtime / logs
              |            |                    |
  +-----------+-----------+            (leaf utilities: no project internals)
  v           v           v
context_engine  workspace  skills
  |               |          |
  +---------------+----------+
                  v
          models / bus / channels
                  |
                  v
                config

Forbidden edges (drawn explicitly):
  agent      -X-> server
  agent      -X-> superagent
  config     -X-> { models, agent, server }
  context_engine -X-> agent
  workspace  -X-> { agent, context_engine }
  skills     -X-> server
  superagent.core -X-> { agent, server, runtime, superagent.{panel,mcp,executor,app,sources,infra} }
  pub        -X-> { runtime, agent, server, models, workspace, context_engine,
                    skills, bus, channels, logs }
  runtime    -X-> { agent, server, models, workspace, context_engine, skills,
                    bus, channels, logs }
  logs       -X-> { runtime, agent, server, models, workspace, context_engine,
                    skills, bus, channels }
```

The reverse dependency is intentional: `server` may import `agent`, but
`agent` must never import `server`. Low-level packages (`config`, `pub`,
`runtime`, `logs`) never import project internals; everything else depends on
them.

## Contract index

The 15 contracts in `pyproject.toml`, in declaration order:

| # | Contract | Type | Effect |
|---|---|---|---|
| 1 | Superagent layered dependency contract | `layers` | `superagent.panel` > `mcp` > `executor` > `app` > `sources` > `infra` > `core`; imports may only flow downward. |
| 2 | Forbidden: superagent.core must stay pure | `forbidden` | `superagent.core` cannot import `superagent.{app,sources,executor,infra,panel}`, `agent`, `server` or `runtime`. |
| 3 | Forbidden: agent must not import superagent | `forbidden` | `agent` cannot import `superagent`. |
| 4 | Server layered dependency contract | `layers` | `server.trigger` > `server.service` > `server.queue | server.DAO` > `server.utils`; imports may only flow downward. |
| 5 | Forbidden: agent must not import server | `forbidden` | `agent` cannot import `server`; the dependency is one-way (`server` -> `agent`). |
| 6 | Forbidden: config must not import models | `forbidden` | `config` cannot import `models`. |
| 7 | Forbidden: pub must not import project internals | `forbidden` | `pub` cannot import `runtime`, `agent`, `server`, `models`, `workspace`, `context_engine`, `skills`, `bus`, `channels`, `logs`. |
| 8 | Forbidden: runtime must not import project internals | `forbidden` | `runtime` cannot import `agent`, `server`, `models`, `workspace`, `context_engine`, `skills`, `bus`, `channels`, `logs`. |
| 9 | Forbidden: logs must not import project internals | `forbidden` | `logs` cannot import `runtime`, `agent`, `server`, `models`, `workspace`, `context_engine`, `skills`, `bus`, `channels`. |
| 10 | Forbidden: config must not import agent | `forbidden` | `config` cannot import `agent`. |
| 11 | Forbidden: config must not import server | `forbidden` | `config` cannot import `server`. |
| 12 | Forbidden: context_engine must not import agent | `forbidden` | `context_engine` cannot import `agent`. |
| 13 | Forbidden: workspace must not import agent | `forbidden` | `workspace` cannot import `agent`. |
| 14 | Forbidden: workspace must not import context_engine | `forbidden` | `workspace` cannot import `context_engine`. |
| 15 | Forbidden: skills must not import server | `forbidden` | `skills` cannot import `server`. |

`root_packages` declared to import-linter: `agent`, `bus`, `channels`,
`config`, `context_engine`, `logs`, `models`, `pub`, `runtime`, `server`,
`skills`, `superagent`, `workspace`.

## Internal layers

Two contracts constrain imports *inside* a package (a layer may import only
from layers listed below it):

```text
superagent.panel
    -> superagent.mcp
    -> superagent.executor
    -> superagent.app
    -> superagent.sources
    -> superagent.infra
    -> superagent.core          # pure; see contract 2

server.trigger                  # HTTP / WS entry points
    -> server.service           # business logic
    -> server.queue | server.DAO   # same layer: persistent queue / data access
    -> server.utils
```

## Keeping the map honest

`uv run --no-sync lint-imports` checks the contracts themselves and should be
run in CI alongside this document. A future consistency check can compare the
contract declarations in `pyproject.toml` with the table above, so the map
cannot drift from the enforced edges.
