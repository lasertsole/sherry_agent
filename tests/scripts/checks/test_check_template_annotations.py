"""Tests for the embedded-Python template annotation gate (audit 1.2, B6/B8)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts" / "checks"))

from check_template_annotations import find_violations, unannotated_defs  # noqa: E402

pytestmark = pytest.mark.unit


def test_real_templates_are_fully_annotated() -> None:
    assert find_violations() == []


def test_missing_return_annotation_is_flagged() -> None:
    missing, parse_error = unannotated_defs("def helper(x: int):\n    return x\n")
    assert parse_error is None
    assert len(missing) == 1
    assert "helper" in missing[0]
    assert "missing return annotation" in missing[0]


def test_missing_param_annotation_is_flagged() -> None:
    missing, parse_error = unannotated_defs("def helper(x) -> int:\n    return x\n")
    assert parse_error is None
    assert len(missing) == 1
    assert "x" in missing[0]


def test_self_and_cls_params_are_exempt() -> None:
    body = "class C:\n    def m(self, x: int) -> int:\n        return x\n"
    missing, parse_error = unannotated_defs(body)
    assert parse_error is None
    assert missing == []


def test_placeholder_substitution_produces_parseable_python() -> None:
    body = "TOKEN = '__RPC_TOKEN_ENV__'\nPORT = __RPC_PORT__\nWRAPPERS = '''__WRAPPERS__'''\ndef f() -> int:\n    return PORT\n"
    missing, parse_error = unannotated_defs(body)
    assert parse_error is None
    assert missing == []
