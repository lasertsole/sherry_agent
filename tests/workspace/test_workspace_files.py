"""Persona file set invariants — no default persona ships in the templates.

``SOUL.md`` / ``ROLE.md`` stay editable through the persona API so users can
still write a role-play, but the shipped language templates carry only neutral
operating instructions and a blank user profile (the Pure built-in).
"""

import pytest

pytestmark = [pytest.mark.unit]

TEMPLATE_LANGS = ("en", "zh", "ja", "ko")


def test_role_file_is_a_system_file():
    """ROLE.md is declared next to SOUL.md/USER.md (this is what puts it in the prompt)."""
    from workspace import ALL_SYSTEM_FILE_NAMES, COMMUNITY_SYSTEM_FILE_NAMES

    assert "ROLE.md" in COMMUNITY_SYSTEM_FILE_NAMES
    assert "ROLE.md" in ALL_SYSTEM_FILE_NAMES


def test_role_file_is_editable_through_the_persona_api():
    """The persona file API (``PUT /system_prompt``) accepts ROLE.md like any other persona file."""
    from server.service.workplace import EDITABLE_SYSTEM_FILE_NAMES

    assert "ROLE.md" in EDITABLE_SYSTEM_FILE_NAMES


@pytest.mark.parametrize("lang", TEMPLATE_LANGS)
def test_templates_ship_neutral_system_files_only(lang):
    """Templates ship the neutral core files; SOUL.md / ROLE.md are persona-only."""
    from config.path import WORKSPACE_TEMPLATE_DIR
    from workspace import ALL_SYSTEM_FILE_NAMES

    template_dir = WORKSPACE_TEMPLATE_DIR / lang
    expected = set(ALL_SYSTEM_FILE_NAMES) - {"SOUL.md", "ROLE.md"}
    for name in expected:
        path = template_dir / name
        assert path.is_file(), f"{lang} template is missing {name}"
        assert path.read_text(encoding="utf-8").strip(), f"{lang}/{name} is empty"
    assert not (template_dir / "SOUL.md").exists()
    assert not (template_dir / "ROLE.md").exists()


@pytest.mark.parametrize("lang", TEMPLATE_LANGS)
def test_templates_carry_no_persona_name(lang):
    """The shipped templates never name a default character."""
    from config.path import WORKSPACE_TEMPLATE_DIR

    template_dir = WORKSPACE_TEMPLATE_DIR / lang
    for path in template_dir.iterdir():
        if path.is_file():
            text = path.read_text(encoding="utf-8")
            for forbidden in (
                "橘雪莉",
                "Tachibana Sherry",
                "远野汉娜",
                "Tono Hannah",
                "타치바나 셰리",
            ):
                assert forbidden not in text, f"{path} still mentions {forbidden}"


def test_neutral_template_reaches_the_system_prompt(tmp_path, monkeypatch):
    """End to end through the real declared list + real template: no persona in the prompt.

    ``_read_static_files`` lazy-copies missing files from the language template
    directory first, so an empty workspace must come out with neutral operating
    instructions and no role-play statement.
    """
    from config.path import WORKSPACE_TEMPLATE_DIR
    from workspace import ALL_SYSTEM_FILE_NAMES
    from workspace.prompt_builder import build_system_prompt

    class FakeMemoryStore:
        """Stand-in for agent.tools.memory.memory_store (no live reads)."""

        def format_for_system_prompt(self, target: str, session_id: str | None = None):
            """Return a fixed block for the memory targets."""
            return {"memory": "MEMORY-V1", "user": "USER-V1", "facts": None}.get(target)

    monkeypatch.setattr("workspace.file_sync.WORKSPACE_DIR", tmp_path)
    monkeypatch.setattr(
        "workspace.file_sync.resolve_workspace_template_dir",
        lambda lang=None: WORKSPACE_TEMPLATE_DIR / "zh",
    )
    monkeypatch.setattr("workspace.prompt_builder.WORKSPACE_DIR", tmp_path)
    monkeypatch.setattr(
        "workspace.prompt_builder.ALL_SYSTEM_FILE_NAMES", list(ALL_SYSTEM_FILE_NAMES)
    )
    monkeypatch.setattr("workspace.prompt_builder.get_skills_text", lambda *a, **k: "")
    monkeypatch.setattr("agent.tools.memory.memory_store", FakeMemoryStore())

    prompt = build_system_prompt()

    assert "助手会根据用户的指示" in prompt
    assert "橘雪莉" not in prompt
    assert "远野汉娜" not in prompt


def test_emptied_persona_file_drops_out_of_the_prompt(tmp_path, monkeypatch):
    """An EMPTY persona file contributes nothing (the coding assistant built-in ships an
    empty soul / user profile: a plain assistant, no role-play).

    Distinct from a missing file: the file exists and is legitimately blank, so
    the prompt simply has no SOUL/USER block — the same `parts` filter that
    drops absent files drops blank ones.
    """
    from workspace.prompt_builder import build_system_prompt

    class FakeMemoryStore:
        """Stand-in for agent.tools.memory.memory_store (no live reads)."""

        def format_for_system_prompt(self, target: str, session_id: str | None = None):
            """No memory blocks in this test."""
            return None

    (tmp_path / "AGENTS.md").write_text("# AGENTS.md\nrules\n", encoding="utf-8")
    (tmp_path / "SOUL.md").write_text("", encoding="utf-8")
    (tmp_path / "USER.md").write_text("\n  \n", encoding="utf-8")

    monkeypatch.setattr("workspace.prompt_builder.WORKSPACE_DIR", tmp_path)
    monkeypatch.setattr(
        "workspace.prompt_builder.ALL_SYSTEM_FILE_NAMES", ["AGENTS.md", "SOUL.md", "USER.md"]
    )
    monkeypatch.setattr("workspace.prompt_builder.get_skills_text", lambda *a, **k: "")
    monkeypatch.setattr("agent.tools.memory.memory_store", FakeMemoryStore())

    prompt = build_system_prompt()

    assert "# AGENTS.md\nrules" in prompt
    assert "SOUL" not in prompt
    assert "USER" not in prompt
