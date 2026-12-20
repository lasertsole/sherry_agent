"""Pre-flight checks for the API process (fail fast, never prompt)."""

from __future__ import annotations

import socket

from loguru import logger

__all__ = ["assert_port_available"]


def assert_port_available(host: str, port: int) -> None:
    """Exit with a clear message when the API port is already taken.

    Robyn's own ``start`` check is an ``input()`` loop: with stdin EOF (a
    desktop/headless launch) it prints "Port ... already in use" / "Invalid
    port number" forever and the process never exits (measured: 64 361 lines
    in one log). The port is part of the deployment contract — silently moving
    to another one strands the desktop shell and the gateway — so refuse to
    start. The caller then passes ``_check_port=False`` to ``app.start``.
    """
    bind_host = "" if host in ("", "0.0.0.0") else host
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind((bind_host, int(port)))
    except OSError as exc:
        logger.error(
            "API port {} is already in use ({}); refusing to start. Stop the process "
            "holding the port or set API_PORT to a free one.",
            port,
            exc,
        )
        raise SystemExit(1) from exc
    finally:
        probe.close()
