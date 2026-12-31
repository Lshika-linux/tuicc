"""Tests for the shell commands of the toggles in the packaged config."""

import os
import subprocess
import tomllib

import pytest

from tuicc.config import DEFAULT_CONFIG_PATH


@pytest.mark.parametrize("radios, is_on", [
    (["yes", "yes"], True),
    (["yes", "no"], False),
    (["no", "yes"], False),
    (["no", "no"], False),
    ([], False),
])
def test_airplane_mode_is_on_only_if_every_radio_is_off(tmp_path, radios, is_on):
    toggles = tomllib.loads(DEFAULT_CONFIG_PATH.read_text())["control"]["toggle"]
    command = next(t for t in toggles if t["label"] == "Airplane Mode")["state"][0]["status_command"]
    rfkill = tmp_path / "rfkill"
    lines = "".join(f"echo '{i}: x: Radio'\necho '\tSoft blocked: {soft}'\n" for i, soft in enumerate(radios))
    rfkill.write_text(f"#!/bin/sh\n{lines}")
    rfkill.chmod(0o755)

    done = subprocess.run(command, shell=True, env={"PATH": f"{tmp_path}:{os.environ['PATH']}"})

    assert (done.returncode == 0) is is_on
