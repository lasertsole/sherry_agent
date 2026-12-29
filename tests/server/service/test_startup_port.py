"""The API port pre-flight: an occupied port fails fast, never prompts.

Robyn's own check asks ``input("Enter a different port: ")`` in a loop; with
stdin at EOF (desktop / headless launch) it logs "Invalid port number" forever
and the process never exits. The library guard raises a typed
``StartupError``; only the ``server.__main__`` entrypoint converts it into an
exit code.
"""

from __future__ import annotations

import socket

import pytest

from server import __main__ as server_main
from server.service.startup import StartupError, assert_port_available

pytestmark = [pytest.mark.unit]


def test_an_occupied_port_is_a_startup_error():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as held:
        held.bind(("127.0.0.1", 0))
        held.listen(1)
        port = held.getsockname()[1]

        with pytest.raises(StartupError, match="already in use") as excinfo:
            assert_port_available("127.0.0.1", port)

    assert str(port) in str(excinfo.value)


def test_a_free_port_passes():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]

    assert_port_available("127.0.0.1", port)  # must not raise


def test_entrypoint_turns_startup_error_into_exit_code(monkeypatch: pytest.MonkeyPatch):
    def _boom() -> None:
        raise StartupError("API port 9000 is already in use")

    monkeypatch.setattr(server_main, "_boot_and_serve", _boom)
    with pytest.raises(SystemExit) as excinfo:
        server_main.main()

    assert excinfo.value.code == 1
