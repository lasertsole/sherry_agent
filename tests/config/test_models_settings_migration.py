"""``.models`` migration: an existing file gains the optional internal families.

The two families (``TASKFLOW_LLM_*`` / ``COMPRESSION_LLM_*``) shipped after
most ``.models`` files were created, and the Model Config panel renders only keys the
file contains — so an existing file must gain the block or the cards never
appear. The append is additive and one-shot.
"""

import json5
import pytest

from config import models_settings as ms

pytestmark = [pytest.mark.unit]


@pytest.fixture()
def existing_models(tmp_path, monkeypatch):
    path = tmp_path / ".models"
    path.write_text('{\n  "MAIN_LLM_PROVIDER": "openai"\n}\n', encoding="utf-8")
    monkeypatch.setattr(ms, "MODELS_CONFIG_PATH", path)
    return path


def test_existing_file_gains_both_optional_families(existing_models):
    ms.ensure_models_config_file()

    data = json5.loads(existing_models.read_text(encoding="utf-8"))
    assert data["MAIN_LLM_PROVIDER"] == "openai"
    assert data["TASKFLOW_LLM_PROVIDER"] == ""
    assert data["TASKFLOW_LLM_MAX_TOKEN"] == 200000
    assert data["COMPRESSION_LLM_PROVIDER"] == ""
    assert data["COMPRESSION_LLM_MAX_OUTPUT_TOKEN"] == ""


def test_existing_file_gains_the_pricing_table(existing_models):
    ms.ensure_models_config_file()

    data = json5.loads(existing_models.read_text(encoding="utf-8"))
    assert data["MAIN_LLM_PROVIDER"] == "openai"
    # The flat key/value file stores the table as a JSON STRING; the loader
    # turns it back into an object.
    table = json5.loads(data["MODEL_PRICING_TABLE"])
    assert table["_default"] == {"input": 0.5, "output": 1.5}


def test_the_append_is_idempotent(existing_models):
    ms.ensure_models_config_file()
    first = existing_models.read_text(encoding="utf-8")
    ms.ensure_models_config_file()

    assert existing_models.read_text(encoding="utf-8") == first
    assert first.count('"TASKFLOW_LLM_PROVIDER"') == 1


def test_a_one_line_document_stays_parseable(tmp_path, monkeypatch):
    """A compact ``{ "KEY": value }`` file is valid JSON5 and must survive."""
    path = tmp_path / ".models"
    path.write_text('{ "MAIN_LLM_NAME": "fresh-name" }', encoding="utf-8")
    monkeypatch.setattr(ms, "MODELS_CONFIG_PATH", path)

    ms.ensure_models_config_file()

    data = json5.loads(path.read_text(encoding="utf-8"))
    assert data["MAIN_LLM_NAME"] == "fresh-name"
    assert data["TASKFLOW_LLM_MAX_TOKEN"] == 200000
    assert data["COMPRESSION_LLM_MAX_TOKEN"] == 200000


def test_the_legacy_128k_floor_is_migrated_in_place(tmp_path, monkeypatch):
    """A file seeded at the old 128K default must not brick the 200K boot gate."""
    path = tmp_path / ".models"
    path.write_text(
        "{\n"
        "  // keep this comment\n"
        '  "MAIN_LLM_MAX_TOKEN": 131072,\n'
        '  "AUXILIARY_LLM_MAX_TOKEN": "131072",\n'
        '  "MAIN_LLM_NAME": "kept",\n'
        "}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(ms, "MODELS_CONFIG_PATH", path)

    ms.ensure_models_config_file()

    text = path.read_text(encoding="utf-8")
    data = json5.loads(text)
    assert data["MAIN_LLM_MAX_TOKEN"] == 200000
    assert data["AUXILIARY_LLM_MAX_TOKEN"] == 200000
    assert data["MAIN_LLM_NAME"] == "kept"
    assert "// keep this comment" in text


def test_another_below_floor_value_is_left_for_the_gate(tmp_path, monkeypatch):
    """Only the exact legacy default is migrated; a real typo must still fail."""
    path = tmp_path / ".models"
    path.write_text('{\n  "MAIN_LLM_MAX_TOKEN": 100000\n}\n', encoding="utf-8")
    monkeypatch.setattr(ms, "MODELS_CONFIG_PATH", path)

    ms.ensure_models_config_file()

    assert json5.loads(path.read_text(encoding="utf-8"))["MAIN_LLM_MAX_TOKEN"] == 100000


def test_a_partially_present_family_is_not_rewritten(existing_models):
    existing_models.write_text('{\n  "TASKFLOW_LLM_PROVIDER": "openai"\n}\n', encoding="utf-8")

    ms.ensure_models_config_file()

    data = json5.loads(existing_models.read_text(encoding="utf-8"))
    assert data["TASKFLOW_LLM_PROVIDER"] == "openai"
    # The other family still arrives; the partial one is left alone.
    assert "COMPRESSION_LLM_PROVIDER" in data


def test_an_unparseable_file_is_never_rewritten(tmp_path, monkeypatch):
    path = tmp_path / ".models"
    original = '{\n  "MAIN_LLM_PROVIDER": \n'
    path.write_text(original, encoding="utf-8")
    monkeypatch.setattr(ms, "MODELS_CONFIG_PATH", path)

    ms.ensure_models_config_file()

    assert path.read_text(encoding="utf-8") == original


def test_existing_pricing_table_gains_new_default_models(tmp_path, monkeypatch):
    """An existing table keeps user edits while gaining newly shipped models."""
    path = tmp_path / ".models"
    path.write_text(
        "{\n"
        '  "MODEL_PRICING_TABLE": "{\\"custom-model\\": {\\"input\\": 1.0, \\"output\\": 2.0}, \\"deepseek-chat\\": {\\"input\\": 0.14, \\"output\\": 0.28}, \\"_default\\": {\\"input\\": 0.5, \\"output\\": 1.5}}",\n'
        '  "MAIN_LLM_NAME": "kept"\n'
        "}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(ms, "MODELS_CONFIG_PATH", path)

    ms.ensure_models_config_file()

    data = json5.loads(path.read_text(encoding="utf-8"))
    table = json5.loads(data["MODEL_PRICING_TABLE"])
    assert table["custom-model"] == {"input": 1.0, "output": 2.0}
    assert table["deepseek-chat"] == {"input": 0.14, "output": 0.28}
    assert table["deepseek-flash"] == {
        "input": 0.15,
        "output": 0.6,
        "cache_read": 0.003,
    }
    assert data["MAIN_LLM_NAME"] == "kept"
    first = path.read_text(encoding="utf-8")
    ms.ensure_models_config_file()
    assert path.read_text(encoding="utf-8") == first
