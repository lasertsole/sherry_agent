"""Business invariants of the tool-output redaction defaults.

Redaction is enabled for surfaces where a credential is a leak, not the subject
of the work. File tools are deliberately excluded so an edit round trip stays
lossless, and prefixes cover tools added later without editing the exact set.
"""

import pytest

from config.features.agent_side.redaction import REDACTION

pytestmark = [pytest.mark.unit]

_LEAKY_SURFACES = frozenset({"terminal", "python_repl", "web", "message_search", "browser"})
_FILE_TOOLS = frozenset({"read_file", "patch_file", "write_file"})


def test_tool_output_redaction_is_enabled_by_default():
    """The middleware must ask the redaction engine for tool results by default."""
    assert REDACTION["tool_output_enabled"] is True


def test_leaky_surfaces_are_in_the_exact_tool_set():
    """Shell output and untrusted content must be redacted before entering context."""
    assert _LEAKY_SURFACES <= set(REDACTION["tool_output_tools"])


def test_file_tools_are_excluded_from_redaction():
    """Masking a value a file tool must edit would corrupt the read-modify-write loop."""
    assert set(REDACTION["tool_output_tools"]).isdisjoint(_FILE_TOOLS)


def test_prefixes_are_nonempty_distinct_and_cover_known_surfaces():
    """Prefixes must be usable substrings and keep MCP/legacy-browser tools covered."""
    prefixes = REDACTION["tool_output_prefixes"]
    assert prefixes
    assert all(prefix and prefix == prefix.strip() for prefix in prefixes)
    assert len(prefixes) == len(set(prefixes))
    assert {"mcp_", "browser_"} <= set(prefixes)
