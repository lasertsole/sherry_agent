"""The stdlib ``logging`` -> loguru bridge: legacy records reach the JSONL sink.

Runs in a subprocess: ``init_logger`` owns the process-global logger (it calls
``logger.remove()`` and ``logging.basicConfig(force=True)``), so doing it in
-process would leak into every other test.
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

pytestmark = [pytest.mark.integration, pytest.mark.timeout(120)]

# tests/logs/test_stdlib_bridge.py -> repo root is 3 dirname levels up.
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_PROBE = """
import json, logging, pathlib, tempfile
from loguru import logger
from logs.logger import init_logger

log_dir = pathlib.Path(tempfile.mkdtemp())
init_logger(log_dir=log_dir, timeout_days=30)

# A stdlib logger with %-style args, exactly the legacy call shape.
std = logging.getLogger("legacy.module")
std.setLevel(logging.DEBUG)
std.warning("hello %s", "world")

# And a loguru record inside a contextualize scope: the bridge must NOT break
# extra inheritance for records that originate in loguru directly.
with logger.contextualize(session_id="sid-1", turn_id="turn-1"):
    std.info("scoped %s line", "stdlib")
    logger.info("scoped loguru line")

logger.complete()

rows = []
for p in log_dir.glob("json/json_*.log"):
    for line in p.read_text(encoding="utf-8").splitlines():
        rows.append(json.loads(line))

warnings = [r for r in rows if r["record"]["message"] == "hello world"]
assert warnings, "stdlib WARNING never reached the JSONL sink"
assert warnings[0]["record"]["level"]["name"] == "WARNING"

scoped = [r for r in rows if r["record"]["message"] == "scoped stdlib line"]
assert scoped, "stdlib INFO in a scope never reached the JSONL sink"
assert scoped[0]["record"]["extra"].get("session_id") == "sid-1"
assert scoped[0]["record"]["extra"].get("turn_id") == "turn-1"

direct = [r for r in rows if r["record"]["message"] == "scoped loguru line"]
assert direct and direct[0]["record"]["extra"].get("session_id") == "sid-1"

print("BRIDGE_OK")
"""


def test_stdlib_logging_reaches_jsonl_with_extra():
    result = subprocess.run(
        [sys.executable, "-c", _PROBE],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert "BRIDGE_OK" in result.stdout, (
        f"bridge probe failed\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )
