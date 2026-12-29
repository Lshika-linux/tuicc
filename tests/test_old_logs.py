import os
import time
from types import SimpleNamespace

import pytest

import main
from tuicc import old_logs, pending_moves
from tuicc.loop_state import LoopState
from tuicc.model import WMState
from tuicc.modules.launcher import LauncherState

DAY = 24 * 60 * 60
NOW = 1_800_000_000


def _log(directory, name, days_old):
    path = directory / name
    path.write_text("something the app has printed")
    os.utime(path, (NOW, NOW - days_old * DAY))
    return path


def _names(directory):
    return sorted(p.name for p in directory.iterdir())


def test_only_logs_older_than_that_are_deleted(tmp_path):
    _log(tmp_path, "launcher_firefox_1700000000.log", 30.1)
    _log(tmp_path, "winrestore_kitty_1700000000.log", 31)
    _log(tmp_path, "crash_1700000000.log", 400)
    _log(tmp_path, "launcher_org.gnome.Nautilus_1700000000123.log", 29.9)
    _log(tmp_path, "crash_1700000001.log", 0)

    old_logs.delete(tmp_path, 30, NOW)

    assert _names(tmp_path) == ["crash_1700000001.log", "launcher_org.gnome.Nautilus_1700000000123.log"]


def test_the_number_of_days_is_what_counts(tmp_path):
    _log(tmp_path, "launcher_firefox_1700000000.log", 5)

    old_logs.delete(tmp_path, 6, NOW)
    assert len(_names(tmp_path)) == 1
    old_logs.delete(tmp_path, 4, NOW)
    assert _names(tmp_path) == []


def test_zero_days_means_never(tmp_path):
    _log(tmp_path, "launcher_firefox_1700000000.log", 4000)

    old_logs.delete(tmp_path, 0, NOW)

    assert len(_names(tmp_path)) == 1


def test_what_tuicc_has_not_written_is_left_alone(tmp_path):
    names = ["notes.log", "launcher_notes.log", "launcher_firefox_1700000000.log.gz", "my_launcher_a_1700000000.log", "crash_report.txt"]
    for name in names:
        _log(tmp_path, name, 400)
    (tmp_path / "launcher_folder_1700000000.log").mkdir()
    os.utime(tmp_path / "launcher_folder_1700000000.log", (0, 0))

    old_logs.delete(tmp_path, 30, NOW)

    assert _names(tmp_path) == sorted([*names, "launcher_folder_1700000000.log"])


def test_a_link_and_the_file_it_points_to_are_left_alone(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    kept = _log(tmp_path, "launcher_kept_1700000000.log", 400)
    link = logs / "launcher_linked_1700000000.log"
    link.symlink_to(kept)
    os.utime(link, (0, 0), follow_symlinks=False)

    old_logs.delete(logs, 30, NOW)

    assert link.is_symlink()
    assert kept.exists()


def test_no_folder_yet_is_fine_and_none_is_made(tmp_path):
    old_logs.delete(tmp_path / "logs", 30, NOW)

    assert not (tmp_path / "logs").exists()


def _refuse(monkeypatch, name, error):
    """Deleting the file of that name fails with error, the others go."""
    unlink = os.unlink
    monkeypatch.setattr(
        old_logs.os, "unlink",
        lambda path: (_ for _ in ()).throw(error(13, "Permission denied", path)) if path.endswith(name) else unlink(path),
    )


def test_one_that_cant_be_deleted_is_reported_after_the_rest_is_gone(tmp_path, monkeypatch):
    stuck = "launcher_b_1700000000.log"
    for name in ("launcher_a_1700000000.log", stuck, "launcher_c_1700000000.log"):
        _log(tmp_path, name, 400)
    _refuse(monkeypatch, stuck, PermissionError)

    with pytest.raises(PermissionError) as error:
        old_logs.delete(tmp_path, 30, NOW)

    assert error.value.filename == str(tmp_path / stuck)
    assert _names(tmp_path) == [stuck]


def test_one_another_tuicc_has_deleted_meanwhile_is_no_error(tmp_path, monkeypatch):
    for name in ("launcher_a_1700000000.log", "launcher_b_1700000000.log"):
        _log(tmp_path, name, 400)
    _refuse(monkeypatch, "launcher_a_1700000000.log", FileNotFoundError)

    old_logs.delete(tmp_path, 30, NOW)

    assert _names(tmp_path) == ["launcher_a_1700000000.log"]  # only because it isn't really gone


def test_every_log_tuicc_writes_is_one_it_deletes_later(tmp_path, monkeypatch):
    # Written by the real code, so that a new name for them can't be
    # forgotten in old_logs.py.
    monkeypatch.setattr(pending_moves, "SPAWN_LOG_DIR", tmp_path)
    provider = SimpleNamespace(no_focus_next_window=lambda pid: None)
    moves = pending_moves.PendingMovesQueue()
    main.write_crash_log(RuntimeError("the bus is gone"))
    main._launch(
        ("App", "true", "org.example.App"), LoopState(focus_id="2"),
        SimpleNamespace(launcher_terminal_command="", launcher_most_used_first=False), WMState(), LauncherState(), provider, moves,
    )
    pending_moves.promote_restore_queue(
        moves, provider, [{"target_region": "2", "app_id": "app", "floating": False}], known_ids=set(),
        now=time.monotonic(), desktop_apps=[("App", "true", "app")],
    )
    assert [name.split("_")[0] for name in _names(tmp_path)] == ["crash", "launcher", "winrestore"]

    old_logs.delete(tmp_path, 30, time.time() + 29 * DAY)
    assert len(_names(tmp_path)) == 3
    old_logs.delete(tmp_path, 30, time.time() + 31 * DAY)
    assert _names(tmp_path) == []
