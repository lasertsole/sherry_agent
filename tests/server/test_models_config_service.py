"""Unit tests for ``server/service/models/config.py`` — the ``.models`` file.

The model configuration left ``.env`` for its own gitignored JSON5 file; the
service answers the same grouped shape GET /env uses (so the Model Config tab renders
it unchanged) and writes line-wise, preserving comments and the 200K floor.
"""

import json5
import pytest

from server.service.models import config as mc

SAMPLE_MODELS = """// 模型配置模板
{
  // main family
  "MAIN_LLM_PROVIDER": "openai",
  "MAIN_LLM_MAX_TOKEN": 200000,
  "MAIN_LLM_ENABLE_THINKING": false,
  "MAIN_LLM_API_KEY": "sk-secret",
  "EMBEDDING_API_NAME": "bge-m3"
}
"""


pytestmark = [pytest.mark.unit]


@pytest.fixture()
def models_file(tmp_path, monkeypatch):
    path = tmp_path / ".models"
    path.write_text(SAMPLE_MODELS, encoding="utf-8")
    monkeypatch.setattr(mc, "MODELS_CONFIG_PATH", path)
    return path


class TestReadModelsConfig:
    def test_groups_follow_the_canonical_order_and_kinds(self, models_file):
        payload = mc.read_models_config()

        assert [g["name"] for g in payload["groups"]] == ["MAIN_LLM", "EMBEDDING"]
        assert [g["kind"] for g in payload["groups"]] == ["model", "model"]
        main = payload["groups"][0]
        assert {e["key"] for e in main["entries"]} == {
            "MAIN_LLM_PROVIDER",
            "MAIN_LLM_MAX_TOKEN",
            "MAIN_LLM_ENABLE_THINKING",
            "MAIN_LLM_API_KEY",
        }

    def test_api_key_values_never_leave_the_backend(self, models_file):
        entries = {e["key"]: e for g in mc.read_models_config()["groups"] for e in g["entries"]}

        secret = entries["MAIN_LLM_API_KEY"]
        assert secret["value"] == ""
        assert secret["secret"] is True
        assert secret["configured"] is True
        assert "sk-secret" not in str(entries)

    def test_an_unset_api_key_reports_not_configured(self, tmp_path, monkeypatch):
        path = tmp_path / ".models"
        path.write_text('{\n  "TTI_API_KEY": ""\n}\n', encoding="utf-8")
        monkeypatch.setattr(mc, "MODELS_CONFIG_PATH", path)

        entry = mc.read_models_config()["groups"][0]["entries"][0]

        assert entry == {
            "key": "TTI_API_KEY",
            "value": "",
            "value_edited": False,
            "secret": True,
            "configured": False,
        }

    def test_values_render_as_ui_strings(self, models_file):
        entries = {
            e["key"]: e["value"] for g in mc.read_models_config()["groups"] for e in g["entries"]
        }

        assert entries["MAIN_LLM_PROVIDER"] == "openai"
        assert entries["MAIN_LLM_MAX_TOKEN"] == "200000"
        assert entries["MAIN_LLM_ENABLE_THINKING"] == "false"

    def test_missing_file_raises(self, tmp_path, monkeypatch):
        monkeypatch.setattr(mc, "MODELS_CONFIG_PATH", tmp_path / "missing.models")

        with pytest.raises(FileNotFoundError):
            mc.read_models_config()

    def test_unknown_keys_are_not_surfaced(self, tmp_path, monkeypatch):
        path = tmp_path / ".models"
        path.write_text(
            '{\n  "NOT_A_MODEL_KEY": "x",\n  "TTI_API_NAME": "tti"\n}\n', encoding="utf-8"
        )
        monkeypatch.setattr(mc, "MODELS_CONFIG_PATH", path)

        keys = {e["key"] for g in mc.read_models_config()["groups"] for e in g["entries"]}
        assert keys == {"TTI_API_NAME"}


class TestWriteModelsConfig:
    def test_writes_typed_values_and_keeps_comments(self, models_file):
        mc.write_models_config({"MAIN_LLM_ENABLE_THINKING": "true", "MAIN_LLM_MAX_TOKEN": "262144"})

        text = models_file.read_text(encoding="utf-8")
        assert "// 模型配置模板" in text
        assert "// main family" in text
        assert '"MAIN_LLM_ENABLE_THINKING": true' in text
        assert '"MAIN_LLM_MAX_TOKEN": 262144' in text
        # The old numeric value is gone (line was replaced, not duplicated).
        assert text.count('"MAIN_LLM_MAX_TOKEN"') == 1

    def test_keeps_a_bak_of_the_pre_write_state(self, models_file):
        mc.write_models_config({"MAIN_LLM_PROVIDER": "anthropic"})

        assert (models_file.parent / ".models.bak").read_text(encoding="utf-8") == SAMPLE_MODELS

    def test_rejects_unknown_keys(self, models_file):
        with pytest.raises(ValueError, match="Unknown models config keys"):
            mc.write_models_config({"NOPE": "1"})

    def test_enforces_the_200k_floor(self, models_file):
        with pytest.raises(ValueError, match="200K"):
            mc.write_models_config({"MAIN_LLM_MAX_TOKEN": "65536"})

    def test_a_rejected_write_leaves_the_file_untouched(self, models_file):
        """A sub-200K value must never reach disk — and no .bak churn either."""
        with pytest.raises(ValueError, match="200K"):
            mc.write_models_config({"MAIN_LLM_MAX_TOKEN": "65536"})

        assert models_file.read_text(encoding="utf-8") == SAMPLE_MODELS
        assert not (models_file.parent / ".models.bak").exists()

    def test_rejects_a_non_integer_max_token(self, models_file):
        with pytest.raises(ValueError, match="must be an integer"):
            mc.write_models_config({"AUXILIARY_LLM_MAX_TOKEN": "lots"})

    def test_a_json_dict_value_stays_a_json_string_on_disk(self, models_file):
        """The pricing table is one scalar line, not a nested multi-line object."""
        mc.write_models_config(
            {
                "MODEL_PRICING_TABLE": (
                    '{"gpt-4o": {"input": 2.5, "output": 10.0}, '
                    '"_default": {"input": 0.5, "output": 1.5}}'
                )
            }
        )

        data = json5.loads(models_file.read_text(encoding="utf-8"))
        assert isinstance(data["MODEL_PRICING_TABLE"], str)
        table = json5.loads(data["MODEL_PRICING_TABLE"])
        assert table["gpt-4o"] == {"input": 2.5, "output": 10.0}
        shown = {
            e["key"]: e["value"] for g in mc.read_models_config()["groups"] for e in g["entries"]
        }
        assert shown["MODEL_PRICING_TABLE"] == data["MODEL_PRICING_TABLE"]

    def test_appends_a_known_key_that_has_no_line(self, models_file):
        mc.write_models_config({"STT_API_NAME": "whisper-large"})

        data = json5.loads(models_file.read_text(encoding="utf-8"))
        assert data["STT_API_NAME"] == "whisper-large"
        # The append did not disturb the existing lines.
        assert data["MAIN_LLM_PROVIDER"] == "openai"


class TestWriteMaxOutputTokens:
    def test_enforces_the_8k_output_floor(self, models_file):
        with pytest.raises(ValueError, match="8K"):
            mc.write_models_config({"MAIN_LLM_MAX_OUTPUT_TOKEN": "4096"})

    def test_accepts_an_empty_output_cap(self, models_file):
        mc.write_models_config({"MAIN_LLM_MAX_OUTPUT_TOKEN": ""})

        text = models_file.read_text(encoding="utf-8")
        assert '"MAIN_LLM_MAX_OUTPUT_TOKEN": ""' in text

    def test_accepts_a_valid_output_cap(self, models_file):
        mc.write_models_config({"MAIN_LLM_MAX_OUTPUT_TOKEN": "32768"})

        text = models_file.read_text(encoding="utf-8")
        assert '"MAIN_LLM_MAX_OUTPUT_TOKEN": 32768' in text

    @pytest.mark.parametrize(
        ("output_key", "window_key"),
        [
            ("MAIN_LLM_MAX_OUTPUT_TOKEN", "MAIN_LLM_MAX_TOKEN"),
            ("AUXILIARY_LLM_MAX_OUTPUT_TOKEN", "AUXILIARY_LLM_MAX_TOKEN"),
            ("TASKFLOW_LLM_MAX_OUTPUT_TOKEN", "TASKFLOW_LLM_MAX_TOKEN"),
            ("COMPRESSION_LLM_MAX_OUTPUT_TOKEN", "COMPRESSION_LLM_MAX_TOKEN"),
        ],
    )
    def test_each_output_cap_must_be_smaller_than_its_context_window(
        self, models_file, output_key, window_key
    ):
        changes = {window_key: "200000", output_key: "200000"}
        if output_key.startswith(("TASKFLOW_", "COMPRESSION_")):
            # An unconfigured optional family follows the auxiliary model, so
            # its own MAX_TOKEN only applies when it has a remote identity.
            changes[f"{output_key.removesuffix('_MAX_OUTPUT_TOKEN')}_PROVIDER"] = "openai"
        with pytest.raises(ValueError, match="smaller than the model context window"):
            mc.write_models_config(changes)

        changes[output_key] = "8192"
        mc.write_models_config(changes)
        assert f'"{output_key}"' in models_file.read_text(encoding="utf-8")

    def test_a_configured_optional_family_uses_the_remote_default_window(self, models_file):
        # TASKFLOW/COMPRESSION with a remote provider and an empty own window
        # use LLM_CLIENT_DEFAULTS["aux_remote_max_tokens"] = 121072.
        with pytest.raises(ValueError, match="effective=121072"):
            mc.write_models_config(
                {
                    "COMPRESSION_LLM_PROVIDER": "openai",
                    "COMPRESSION_LLM_MAX_OUTPUT_TOKEN": "121072",
                }
            )

        mc.write_models_config(
            {
                "COMPRESSION_LLM_PROVIDER": "openai",
                "COMPRESSION_LLM_MAX_OUTPUT_TOKEN": "121071",
            }
        )


class TestOptionalInternalFamilies:
    """The TaskFlow-decision and compression families use the same guards."""

    def test_groups_render_in_the_canonical_position(self, tmp_path, monkeypatch):
        path = tmp_path / ".models"
        path.write_text(
            '{\n  "MAIN_LLM_PROVIDER": "openai",\n'
            '  "TASKFLOW_LLM_PROVIDER": "",\n'
            '  "COMPRESSION_LLM_PROVIDER": ""\n}\n',
            encoding="utf-8",
        )
        monkeypatch.setattr(mc, "MODELS_CONFIG_PATH", path)

        payload = mc.read_models_config()

        assert [g["name"] for g in payload["groups"]] == [
            "MAIN_LLM",
            "TASKFLOW_LLM",
            "COMPRESSION_LLM",
        ]
        assert all(g["kind"] == "model" for g in payload["groups"])

    @pytest.mark.parametrize("key", ["TASKFLOW_LLM_MAX_TOKEN", "COMPRESSION_LLM_MAX_TOKEN"])
    def test_enforces_the_200k_floor(self, models_file, key):
        with pytest.raises(ValueError, match="200K"):
            mc.write_models_config({key: "65536"})

        mc.write_models_config({key: "200000"})
        assert json5.loads(models_file.read_text(encoding="utf-8"))[key] == 200000

    @pytest.mark.parametrize(
        "key",
        [
            "AUXILIARY_LLM_MAX_OUTPUT_TOKEN",
            "TASKFLOW_LLM_MAX_OUTPUT_TOKEN",
            "COMPRESSION_LLM_MAX_OUTPUT_TOKEN",
        ],
    )
    def test_enforces_the_8k_output_floor(self, models_file, key):
        with pytest.raises(ValueError, match="8K"):
            mc.write_models_config({key: "4096"})

        mc.write_models_config({key: ""})
        assert json5.loads(models_file.read_text(encoding="utf-8"))[key] == ""
