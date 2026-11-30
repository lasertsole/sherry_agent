"""``write_file`` accepts ``content`` as an alias for ``text`` (measured 2026-11-30).

The model sent ``{"file_path": …, "content": …}`` four times and every call
failed with ``text: Field required`` — the generic LangChain wrapper hid which
field was missing. The model-facing schema is frozen (``WriteFileInput``
verbatim, see ``test_tool_schema_goldens``), so the alias is a BEFORE validator
and the schema stays byte-identical.
"""

from __future__ import annotations

import pytest

from agent.tools.file_tools.write_file import FormattedWriteFileInput

pytestmark = [pytest.mark.unit]


def test_content_maps_to_text_when_text_is_missing() -> None:
    payload = FormattedWriteFileInput(file_path="x.ts", content="hello")

    assert payload.text == "hello"


def test_text_wins_when_both_are_present() -> None:
    payload = FormattedWriteFileInput(file_path="x.ts", text="real", content="other")

    assert payload.text == "real"
