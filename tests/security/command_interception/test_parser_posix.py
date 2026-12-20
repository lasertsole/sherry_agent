"""POSIX parser: segmentation, wrappers, -c recursion, suspicious constructs."""

from __future__ import annotations

import pytest

from agent.security.command_interception.parser import (
    MAX_VARIANTS,
    parse_command,
)

pytestmark = [pytest.mark.unit]


def test_quotes_prevent_segment_splitting():
    parsed = parse_command("git commit -m 'a && b; c | d' && echo done")
    assert [seg.argv[0] for seg in parsed.segments] == ["git", "echo"]
    assert parsed.segments[0].argv == ("git", "commit", "-m", "a && b; c | d")
    assert parsed.segments[1].connector == "&&"


def test_operators_are_preserved_as_connectors():
    parsed = parse_command("a; b && c || d | e")
    assert [seg.connector for seg in parsed.segments] == ["", ";", "&&", "||", "|"]
    assert [seg.argv[0] for seg in parsed.segments] == ["a", "b", "c", "d", "e"]


def test_wrappers_are_unwrapped_with_depth():
    parsed = parse_command("sudo -u root env FOO=1 nohup rm -rf .git")
    target = [s for s in parsed.segments if s.argv and s.argv[0] == "rm"]
    assert target, parsed.segments
    assert target[0].argv == ("rm", "-rf", ".git")
    assert target[0].wrapper_depth >= 3


def test_sudo_end_of_options_and_env_assignments():
    parsed = parse_command("FOO=bar sudo -- env BAR=1 echo hi")
    assert parsed.segments[0].argv == ("echo", "hi")
    assert parsed.segments[0].wrapper_depth == 2


def test_shell_c_recursion():
    parsed = parse_command("bash -lc 'git push --force origin main'")
    progs = [s.argv[0] for s in parsed.segments if s.argv]
    assert "git" in progs
    inner = next(s for s in parsed.segments if s.argv and s.argv[0] == "git")
    assert inner.inner_depth == 1


def test_cmd_c_recursion():
    parsed = parse_command('cmd /c "echo hi & del /f x"', platform="windows", shell="cmd")
    progs = [s.argv[0].lower() for s in parsed.segments if s.argv]
    assert "del" in progs


def test_inner_depth_is_bounded():
    raw = 'bash -c "bash -c \'bash -c \\"bash -c echo hi\\"\'"'
    parsed = parse_command(raw)
    assert parsed.segments
    assert all(seg.inner_depth <= 3 for seg in parsed.segments)


def test_variant_cap_and_truncation():
    raw = " && ".join(f"echo {i}" for i in range(MAX_VARIANTS + 10))
    parsed = parse_command(raw)
    assert len(parsed.segments) <= MAX_VARIANTS
    assert parsed.truncated is True


@pytest.mark.parametrize(
    ("raw", "marker"),
    [
        ("echo $(whoami)", "command_substitution"),
        ("echo `whoami`", "backtick"),
        ("cat <<EOF\nhi\nEOF", "heredoc"),
        ("printf $'\\x41'", "ansi_c_quoting"),
        ("echo cm0= | base64 -d | sh", "base64_pipe_sh"),
        ("powershell -EncodedCommand SQBFAFgA", "encoded_command"),
    ],
)
def test_suspicious_constructs_are_flagged(raw, marker):
    parsed = parse_command(raw)
    assert marker in parsed.suspicious


def test_single_quoted_dollar_is_not_suspicious():
    parsed = parse_command("echo 'literal $(not) `x`'")
    assert "command_substitution" not in parsed.suspicious
    assert "backtick" not in parsed.suspicious


def test_unbalanced_quote_records_parse_error():
    parsed = parse_command("echo 'unterminated")
    assert parsed.parse_errors


def test_windows_ampersand_splitting_only_for_cmd_shell():
    pc = parse_command("echo a & del /f b", platform="posix", shell="sh")
    assert len(pc.segments) == 1
    wc = parse_command("echo a & del /f b", platform="windows", shell="cmd")
    assert [s.argv[0].lower() for s in wc.segments if s.argv] == ["echo", "del"]
