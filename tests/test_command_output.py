"""Tests for command_output(): what every parsed command-line tool goes
through. Run against a real shell, the only thing every machine has.
"""

import pytest

from tuicc.command_output import command_output


def test_returns_what_the_tool_printed():
    assert command_output("sh", "-c", "echo one; echo two") == "one\ntwo\n"


def test_a_failure_carries_the_tools_own_last_words():
    with pytest.raises(RuntimeError, match="^Node '99999' not found$"):
        command_output("sh", "-c", "echo usage: ... >&2; echo \"Node '99999' not found\" >&2; exit 3")


def test_a_silent_failure_still_names_the_tool():
    with pytest.raises(RuntimeError, match=r"sh failed \(exit code 3\)"):
        command_output("sh", "-c", "exit 3")


def test_a_missing_tool_is_not_an_empty_answer():
    # This text is on the screen, so it must not be "[Errno 2] No such file".
    with pytest.raises(FileNotFoundError, match="^no-such-tool-here is not installed$"):
        command_output("no-such-tool-here")


def test_the_users_language_does_not_reach_the_tool(monkeypatch):
    monkeypatch.setenv("LANG", "cs_CZ.UTF-8")
    monkeypatch.setenv("LC_ALL", "cs_CZ.UTF-8")
    monkeypatch.setenv("LANGUAGE", "cs")

    assert command_output("sh", "-c", 'echo "$LC_ALL,$LANGUAGE"') == "C.UTF-8,\n"


def test_output_that_is_not_valid_text_does_not_raise():
    assert command_output("sh", "-c", r"printf 'a\377b'") == "a\ufffdb"
