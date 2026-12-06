"""The API port pre-flight: an occupied port must exit, never prompt.

Robyn's own check asks ``input("Enter a different port: ")`` in a loop; with
stdin at EOF (desktop / headless launch) it logs "Invalid port number" forever
and the process never exits. The guard fails fast before ``app.start``.
"""

from __future__ import annotations

import socket

import pytest

from server.service.startup import assert_port_available

pytestmark = [pytest.mark.unit]


def test_an_occupied_port_is_a_fatal_startup_error():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as held:
        held.bind(("127.0.0.1", 0))
        held.listen(1)
        port = held.getsockname()[1]

        with pytest.raises(SystemExit) as excinfo:
            assert_port_available("127.0.0.1", port)

    assert excinfo.value.code == 1


def test_a_free_port_passes():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]

    assert_port_available("127.0.0.1", port)  # must not raise
