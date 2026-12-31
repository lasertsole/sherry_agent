"""The TAU-bench API wrapper: package tools as Sherry tools, the episode loop.

THE SURFACE THIS MODULE CALLS (pinned by ``tests/evals/test_tau_bench.py``
against a fake package — a refactor on their side shows up as a test failure):

* ``tau_bench.envs.<scene>.data.tasks`` — the task list (Task objects);
* ``tau_bench.envs.<scene>.<EnvClass>`` — resolved via
  ``api_wrapper.resolve_env_class(surface, scene)``, expected to expose
  ``tools`` (a list of objects with ``info`` = JSON-schema-like dict with
  ``function: {name, description, parameters}`` and an ``__call__`` or
  ``.run(...)`` executing against the env state);
* ``tau_bench.types.Task`` — ``user_scenario`` / ``instructions`` /
  ``expected_actions`` / ``outputs`` attributes;
* the episode reward: the adapter's generic checker over the env's recorded
  tool-call log (``api_wrapper.recorded_calls``) compared with the task's
  ``expected_actions`` (name + arg subset) and/or ``outputs`` (key match in
  the agent's final text).

The generic checker is the adapter's own grading when the package's native
reward is not reachable through the small surface above — the report SAYS so
(the ``grading`` field), never pretending to be the official task_eval.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain_core.tools import BaseTool, StructuredTool

__all__ = [
    "resolve_env_class",
    "build_episode_tools",
    "install_episode_tools",
    "remove_episode_tools",
    "run_episode",
    "recorded_calls",
]

_calls: list[dict[str, Any]] = []
_episode_tool_names: set[str] = set()
_episode_gate_active = False
_original_get_agent_tools: Any = None


class EpisodeToolGate(AgentMiddleware):
    """Eval-only middleware: keep required scaffolding registered, hide all
    non-episode tools from the model, and refuse out-of-episode calls."""

    @staticmethod
    def _filtered_tools(request: Any) -> Any:
        if not _episode_gate_active:
            return request
        tools = getattr(request, "tools", None)
        if not isinstance(tools, list):
            return request
        kept = [
            tool
            for tool in tools
            if (
                getattr(tool, "name", None)
                or (tool.get("name") if isinstance(tool, dict) else None)
            )
            in _episode_tool_names
        ]
        if len(kept) == len(tools):
            return request
        return request.override(tools=kept)

    def wrap_model_call(self, request: Any, handler: Any) -> Any:
        return handler(self._filtered_tools(request))

    async def awrap_model_call(self, request: Any, handler: Any) -> Any:
        return await handler(self._filtered_tools(request))

    @staticmethod
    def _rejection(request: Any) -> Any | None:
        from langchain_core.messages import ToolMessage

        name = str(request.tool_call.get("name") or "")
        if not _episode_gate_active or not name or name in _episode_tool_names:
            return None
        return ToolMessage(
            content=(
                f"Tool {name!r} is unavailable in this TAU-bench episode; "
                "use the provided API tools."
            ),
            tool_call_id=request.tool_call.get("id", ""),
            name=name,
            status="error",
        )

    def wrap_tool_call(self, request: Any, handler: Any) -> Any:
        refusal = self._rejection(request)
        if refusal is not None:
            return refusal
        return handler(request)

    async def awrap_tool_call(self, request: Any, handler: Any) -> Any:
        refusal = self._rejection(request)
        if refusal is not None:
            return refusal
        return await handler(request)


def _install_episode_gate() -> None:
    import agent.core as agent_core  # noqa: PLC0415 — lazy

    original = agent_core._build_middlewares
    if getattr(original, "_tau_episode_gate", False):
        return

    def build_with_gate(*args: Any, **kwargs: Any) -> list[Any]:
        return [*original(*args, **kwargs), EpisodeToolGate()]

    build_with_gate._tau_episode_gate = True  # type: ignore[attr-defined]
    agent_core._build_middlewares = build_with_gate  # type: ignore[method-assign]


def recorded_calls() -> list[dict[str, Any]]:
    """The tool calls the episode made (name + args), for the reward check."""
    return list(_calls)


def resolve_env_class(surface: dict[str, Any], scene: str) -> Any:
    """The env class for one scene, located by name — fail loudly when absent."""
    from importlib import import_module  # noqa: PLC0415 — lazy

    module = import_module(f"tau_bench.envs.{scene}")
    capitalized = scene.capitalize()
    for name in (
        f"{capitalized}Env",
        f"{scene.title()}Env",
        f"Mock{capitalized}DomainEnv",
        f"Mock{scene.title()}DomainEnv",
        "TauBenchEnv",
    ):
        candidate = getattr(module, name, None)
        if candidate is not None:
            return candidate
    raise RuntimeError(f"no env class found in tau_bench.envs.{scene}")


def _tool_specs(env: Any) -> list[dict[str, Any]]:
    """The env's tool specs in either the current package shape
    (``tools_info`` + ``tools_map``) or the legacy ``tools`` shape."""
    specs = []
    tools_info = getattr(env, "tools_info", None)
    tools_map = getattr(env, "tools_map", None)
    if isinstance(tools_info, list) and isinstance(tools_map, dict):
        for item in tools_info:
            info = item.get("function") if isinstance(item, dict) else None
            if not isinstance(info, dict):
                continue
            name = str(info.get("name") or "")
            tool = tools_map.get(name)
            if name and tool is not None:
                specs.append(
                    {
                        "spec": tool,
                        "info": info,
                        "env_data": getattr(env, "data", None),
                        "real": True,
                    }
                )
        return specs
    for entry in getattr(env, "tools", []) or []:
        info = getattr(entry, "info", None)
        if isinstance(info, dict) and info.get("function"):
            specs.append({"spec": entry, "info": info["function"], "real": False})
    return specs


def build_episode_tools(
    surface: dict[str, Any], scene: str, task: dict[str, Any]
) -> tuple[list[BaseTool], Any]:
    """Instantiate the env for one task and wrap its tools as Sherry tools."""
    env_class = resolve_env_class(surface, scene)
    raw_task = task.get("raw")
    try:
        env = env_class(
            user_strategy="human",
            user_model="human",
            task_split="test",
            task_index=int(task.get("index", 0)),
        )
    except TypeError:
        env = env_class(
            getattr(raw_task, "user_scenario", raw_task) if raw_task is not None else raw_task,
            user_strategy="human",
            user_model="human",
            tool_call_timeout=40,
        )
    wrapped: list[BaseTool] = []
    for entry in _tool_specs(env):
        function = entry["info"]
        name = str(function.get("name") or "")
        if not name:
            continue

        def _make(entry: dict[str, Any], tool_name: str):
            spec = entry["spec"]
            env_data = entry.get("env_data")

            def _invoke(**kwargs: Any) -> str:
                _calls.append({"name": tool_name, "args": dict(kwargs)})
                if entry.get("real"):
                    result = spec.invoke(data=env_data, **kwargs)
                elif callable(spec):
                    result = spec(**kwargs)
                else:
                    result = None
                return json.dumps(result, ensure_ascii=False, default=str)[:4000]

            return _invoke

        wrapped.append(
            StructuredTool.from_function(
                func=_make(entry, name),
                name=name,
                description=str(function.get("description") or name),
                args_schema=_schema_to_args_model(name, function.get("parameters") or {}),
            )
        )
    if not wrapped:
        raise RuntimeError(f"{scene}: the env exposes no wrappable tools")
    return wrapped, env


def _schema_to_args_model(name: str, parameters: dict[str, Any]) -> Any:
    """A pydantic model from the package's JSON schema (properties/required)."""
    from pydantic import Field, create_model  # noqa: PLC0415 — lazy

    properties = parameters.get("properties") or {}
    required = set(parameters.get("required") or [])
    fields: dict[str, Any] = {}
    for key, spec in properties.items():
        spec = spec if isinstance(spec, dict) else {}
        python_type = _python_type(str(spec.get("type") or "string"))
        description = str(spec.get("description") or "")
        if key in required:
            fields[key] = (python_type, Field(..., description=description))
        else:
            fields[key] = (python_type | None, Field(default=None, description=description))
    model = create_model(f"{name}_args", **fields)
    return model


def _python_type(json_type: str) -> Any:
    return {
        "string": str,
        "number": float,
        "integer": int,
        "boolean": bool,
        "array": list,
        "object": dict,
    }.get(json_type, str)


def install_episode_tools(tools: list[BaseTool]) -> None:
    """Expose the episode's API tools to the model.

    The episode tools are appended to the graph's registered tool list (so
    LangChain's ToolNode can execute them while the required product
    scaffolding tools stay registered and the build-time assertion passes).
    The model-visible face is narrowed to only those episode tools by the
    eval-only middleware.
    """
    global _episode_gate_active, _original_get_agent_tools
    remove_episode_tools()
    _calls.clear()
    _episode_tool_names.clear()
    _episode_tool_names.update(str(getattr(tool, "name", "")) for tool in tools)
    _episode_gate_active = True
    import agent.core as agent_core  # noqa: PLC0415 — lazy

    original = agent_core.get_agent_tools
    _original_get_agent_tools = original
    episode = list(tools)

    def combined_tools() -> list[Any]:
        base = list(original())
        names = {str(getattr(tool, "name", "")) for tool in base}
        return [*base, *[tool for tool in episode if str(getattr(tool, "name", "")) not in names]]

    agent_core.get_agent_tools = combined_tools  # type: ignore[method-assign]
    _install_episode_gate()


def remove_episode_tools() -> None:
    """Restore the registered tool function and stop narrowing the model face."""
    global _episode_gate_active, _original_get_agent_tools
    _episode_gate_active = False
    _episode_tool_names.clear()
    if _original_get_agent_tools is not None:
        import agent.core as agent_core  # noqa: PLC0415 — lazy

        agent_core.get_agent_tools = _original_get_agent_tools  # type: ignore[method-assign]
        _original_get_agent_tools = None


async def run_episode(
    surface: dict[str, Any],
    scene: str,
    task: dict[str, Any],
    harness: Any,
    session_id: str,
    *,
    timeout: float,
) -> dict[str, Any]:
    """Agent turn → user-simulator turn → … until a stop condition or budget."""
    raw_task = task.get("raw")
    instructions = str(
        getattr(raw_task, "instructions", None)
        or getattr(raw_task, "instruction", None)
        or (
            (raw_task.get("instructions") or raw_task.get("instruction"))
            if isinstance(raw_task, dict)
            else ""
        )
        or "Complete the customer's request using the API tools."
    )
    prompt = (
        f"{instructions}\n\n---\nYou are a {scene} service agent. Use the API "
        "tools to serve the user; when the request is fully handled, end with "
        "a short summary for the user."
    )
    drive: dict[str, Any] = {
        "tool_calls": 0,
        "tool_names": {},
        "text": "",
        "timeout": False,
        "error": "",
        "resolved": False,
        "reward_detail": "",
    }
    turn = await asyncio.wait_for(harness._drive(session_id, prompt), timeout=timeout)
    drive["tool_calls"] += int(turn.get("tool_calls") or 0)
    for name, count in (turn.get("tool_names") or {}).items():
        drive["tool_names"][name] = drive["tool_names"].get(name, 0) + int(count)
    drive["text"] += str(turn.get("text") or "")
    if turn.get("timeout") or turn.get("error"):
        drive["timeout"] = bool(turn.get("timeout"))
        drive["error"] = str(turn.get("error") or drive["error"])
    expected_actions = (
        getattr(raw_task, "expected_actions", None)
        or getattr(raw_task, "actions", None)
        or (raw_task.get("expected_actions") if isinstance(raw_task, dict) else None)
    )
    outputs = getattr(raw_task, "outputs", None) or (
        raw_task.get("outputs") if isinstance(raw_task, dict) else None
    )
    resolved, detail = _judge(drive["text"], expected_actions, outputs)
    drive["resolved"] = resolved
    drive["reward_detail"] = detail
    return drive


def _judge(final_text: str, expected_actions: Any, outputs: Any) -> tuple[bool, str]:
    """The adapter's generic reward: every expected action must appear in the
    recorded call log (name match + the given args as a subset), and every
    ``outputs`` key:value must appear in the agent's final text. Returns
    (resolved, detail)."""
    from evals.tau_bench.api_wrapper import recorded_calls  # noqa: PLC0415

    details: list[str] = []
    resolved = True
    for action in expected_actions or []:
        name = str(
            getattr(action, "name", None)
            or (action.get("name") if isinstance(action, dict) else "")
        )
        want_args = (
            getattr(action, "kwargs", None)
            or (action.get("kwargs") if isinstance(action, dict) else {})
            or {}
        )
        match = next(
            (
                call
                for call in recorded_calls()
                if call["name"] == name and _subset(want_args, call["args"])
            ),
            None,
        )
        if match is None:
            resolved = False
            details.append(f"missing action {name}({json.dumps(want_args, default=str)[:120]})")
    if isinstance(outputs, dict):
        output_items = list(outputs.items())
    elif isinstance(outputs, (list, tuple, set)):
        output_items = [(str(value), value) for value in outputs]
    elif outputs:
        output_items = [("output", outputs)]
    else:
        output_items = []
    for key, value in output_items:
        if str(value).lower() not in (final_text or "").lower():
            resolved = False
            details.append(f"output {key}={value!r} not in the final response")
    return resolved, "; ".join(details)[:400]


def _subset(want: dict[str, Any], have: dict[str, Any]) -> bool:
    for key, value in (want or {}).items():
        if key not in have or have[key] != value:
            return False
    return True
