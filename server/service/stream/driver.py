"""Shared WS stream driver for turn generators.

Three sites drive an ``async_generate``-style chunk stream and forward the
same WS frame contract — the agent WS handler's ``_run_stream``
(``server/trigger/ws/messages.py``), the queue executor's
``WsTurnExecutor._drive`` (``server/service/turn_runner.py``) and the idle
auto-turn's ``_drive_turn`` (``server/service/lifecycle/auto_turn.py``):

    consume stream → forward ``chunk`` frames (``meta`` captured aside) →
    post-stream HITL-interrupt / done detection → ``stopped`` on cancel /
    ``error`` on failure → per-site finally cleanup.

This module extracts that loop as a Template Method. Each site defines a
small subclass overriding only its site-specific knobs:

- ``send_frame``        — the site's best-effort send (its own ``_send_ws``,
                          preserving per-site ``ensure_ascii`` / log wording);
- ``check_interrupt``   — the site's pending-interrupt lookup, resolved from
                          the site's module globals at call time so test
                          monkeypatching of the site module keeps working;
- ``apply_hitl_pending``— the site's HITL flag writer (the auto turn
                          historically never set the flag → keeps the no-op);
- ``log_*`` hooks       — the site's log wording/levels (the auto turn logs
                          nothing on interrupt/cancel);
- ``on_finish``         — the site's finally cleanup (task-slot release +
                          ``on_turn_finished(claim_row_id)`` for the WS
                          handler; no-op for the queue executor, whose
                          ``execute()`` finally owns cleanup; ``on_turn_finished``
                          with no row for the auto turn);
- ``done_*`` attrs      — the done-frame fallbacks when no ``meta`` chunk
                          arrived. Wire-visible per site: the ws paths send
                          ``""``/``0`` while the auto turn historically sends
                          ``null``.

Only stdlib + loguru (plus a ``TYPE_CHECKING``-only robyn protocol) are
imported here so ``turn_runner`` can import this module eagerly without the
circular-import poison described in its docstring.
"""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING, Any
from collections.abc import AsyncGenerator, Mapping

if TYPE_CHECKING:
    from robyn import WebSocketAdapter


class StreamDriver:
    done_model_name: Any = ""
    done_input_tokens: Any = 0
    done_output_tokens: Any = 0
    done_reasoning_tokens: Any = 0
    done_finish_reason: Any = ""

    def __init__(
        self,
        session_id: str,
        websocket: WebSocketAdapter | None,
        turn_info: Mapping[str, Any] | None = None,
        turn_id: str = "",
    ) -> None:
        self.session_id = session_id
        self.websocket = websocket
        # The turn identity every frame carries. Generation turns derive it from
        # their turn_info; resume and auto-turn sites pass it explicitly (their
        # turn_info is absent). Empty is legal for an old/unknown turn.
        self.turn_id = turn_id or (str(turn_info.get("turn_id") or "") if turn_info else "")
        # Generation turns carry the batch's turn identity; HITL resume and the
        # idle auto-turn pass None (no ``turn_started`` frame, empty
        # ``message_ids``). ``turn_info`` is a plain mapping with a ``turn_id``
        # and the claimed rows' ``message_ids`` -- kept transport-plain so this
        # module stays import-light (no server.service dependency).
        self.turn_info = turn_info

    def _message_ids(self) -> list[str]:
        if not self.turn_info:
            return []
        raw = self.turn_info.get("message_ids") or []
        return [str(mid) for mid in raw if mid is not None]

    def _resumable(self) -> bool:
        """Whether an interrupted answer of this session can be continued.

        Lazy import on purpose: this module stays stdlib+loguru so
        ``turn_runner`` can import it eagerly (see the module docstring), and the
        call itself is one register read on a terminal frame.
        """
        try:
            from server.service.interrupt.resumable import has_breakpoint

            return has_breakpoint(self.session_id)
        except Exception:  # noqa: BLE001 - an additive flag must never fail a frame
            return False

    async def _send_turn_started(self) -> None:
        await self.send_frame(
            {
                "event": "turn_started",
                "session_id": self.session_id,
                "turn_id": self.turn_id or None,
                "message_ids": self._message_ids(),
            }
        )

    # ---- site hooks -----------------------------------------------------

    async def send_frame(self, payload: dict[str, Any]) -> None:
        raise NotImplementedError

    def public_error(self, exc: Exception) -> str:
        """Client-facing text for a failed turn (site hook).

        The default is the exception's own text; the WS and auto-turn sites
        override it with ``stream_diag.public_error_text`` so an internal detail
        never reaches the client — this module stays free of server imports.
        """
        return str(exc)

    async def check_interrupt(self) -> dict[str, Any] | None:
        raise NotImplementedError

    def apply_hitl_pending(self) -> None:
        """Flag the session as HITL-pending after a hitl_request frame."""

    def log_interrupt(self, interrupt: dict[str, Any]) -> None:
        """Log the detected HITL interrupt (site wording)."""

    def log_cancelled(self) -> None:
        """Log the cancel (site wording; the auto turn logs nothing)."""

    def log_error(self, exc: Exception, elapsed: float) -> None:
        """Log the failure (site wording/level)."""

    async def on_finish(self) -> None:
        """Site cleanup, awaited on every exit path."""

    # ---- template -------------------------------------------------------

    async def drive(self, source: AsyncGenerator[dict[str, str]]) -> None:
        """Consume *source* to completion, forwarding the turn's WS frames."""
        start_time = time.time()
        meta: dict[str, Any] = {}
        try:
            if self.turn_info is not None:
                # ONCE per generation turn, before any chunk: lets the client
                # bind its optimistic bubbles to this turn's claimed rows.
                await self._send_turn_started()
            async for chunk in source:
                if not isinstance(chunk, dict):
                    continue
                if chunk.get("type") == "meta":
                    # Model metadata travels to the client on the done frame,
                    # not as a regular chunk.
                    meta = {k: v for k, v in chunk.items() if k != "type"}
                    continue
                await self.send_frame({"event": "chunk", "session_id": self.session_id, **chunk})

            # After the stream ends, check if the agent paused for HITL approval.
            interrupt = await self.check_interrupt()
            if interrupt:
                self.log_interrupt(interrupt)
                await self.send_frame(
                    {
                        "event": "hitl_request",
                        "session_id": self.session_id,
                        "turn_id": self.turn_id,
                        "content": interrupt,
                        "message_ids": self._message_ids(),
                    }
                )
                self.apply_hitl_pending()
            else:
                await self.send_frame(
                    {
                        "event": "done",
                        "session_id": self.session_id,
                        "turn_id": self.turn_id,
                        "content": "",
                        "model_name": meta.get("model_name", self.done_model_name),
                        "input_tokens": meta.get("input_tokens", self.done_input_tokens),
                        "output_tokens": meta.get("output_tokens", self.done_output_tokens),
                        "reasoning_tokens": meta.get(
                            "reasoning_tokens", self.done_reasoning_tokens
                        ),
                        "finish_reason": meta.get("finish_reason", self.done_finish_reason),
                        # Additive: a heartbeat timeout ends the turn normally, so
                        # the client learns about a continue-able answer here.
                        "resumable": self._resumable(),
                        "message_ids": self._message_ids(),
                    }
                )
        except asyncio.CancelledError:
            # asyncio.Task.cancel() landed; the generator already yields
            # "Request cancelled" (left inside the stream) and resets answering.
            self.log_cancelled()
            await self.send_frame(
                {
                    "event": "stopped",
                    "session_id": self.session_id,
                    "turn_id": self.turn_id,
                    "content": "Request cancelled",
                    "resumable": self._resumable(),
                    "message_ids": self._message_ids(),
                }
            )
            raise
        except Exception as e:
            elapsed = time.time() - start_time
            self.log_error(e, elapsed)
            await self.send_frame(
                {
                    "event": "error",
                    "session_id": self.session_id,
                    "turn_id": self.turn_id,
                    # The full text (with any internal paths/identifiers) stays
                    # in the server log; the client gets the public summary.
                    "content": self.public_error(e),
                    "message_ids": self._message_ids(),
                }
            )
        finally:
            await self.on_finish()
