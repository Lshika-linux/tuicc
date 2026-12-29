"""Tests for launch_counts.py: the file in which tuicc counts how often
each app was started. What the launcher makes of it is in
test_launcher.py.
"""

import tomllib

import pytest

from tuicc import launch_counts


@pytest.fixture
def path(tmp_path, monkeypatch):
    path = tmp_path / "tuicc" / "launches.toml"
    monkeypatch.setattr(launch_counts, "LAUNCHES_PATH", path)
    return path


def test_nothing_was_started_yet(path):
    assert launch_counts.load() == {}
    assert not path.exists()


def test_every_launch_counts(path):
    for app in ("firefox", "kitty", "firefox"):
        counts = launch_counts.add(app)

    assert counts == launch_counts.load() == {"firefox": 2, "kitty": 1}


def test_the_most_used_app_is_on_top_of_the_file(path):
    for app in ("micro", "firefox", "anki", "firefox"):
        launch_counts.add(app)

    lines = [line for line in path.read_text().splitlines() if line and not line.startswith("#")]
    assert lines == ["firefox = 2", "anki = 1", "micro = 1"]


def test_the_file_says_what_it_is(path):
    launch_counts.add("firefox")

    assert path.read_text().startswith("# How often you started each app")


@pytest.mark.parametrize("app", ["org.gnome.Nautilus", 'my "own" app', "hra č. 1"])
def test_any_file_name_will_do(path, app):
    # Unquoted, the dots would make tables of it.
    launch_counts.add(app)
    launch_counts.add(app)

    assert launch_counts.load() == {app: 2}
    assert tomllib.loads(path.read_text(encoding="utf-8")) == {app: 2}


def test_what_the_user_changed_in_the_file_counts(path):
    launch_counts.add("firefox")
    path.write_text("kitty = 7\n")

    assert launch_counts.add("kitty") == {"kitty": 8}


@pytest.mark.parametrize("text", ["firefox = ", "firefox = 'often'", "firefox = true", "firefox = 1.5", "firefox = -1", "org.gnome.Files = 3"],
                         ids=["not TOML", "a word", "a boolean", "a fraction", "less than nothing", "an id with dots, unquoted"])
def test_a_file_with_a_mistake_in_it_is_reported_and_left_alone(path, text):
    path.parent.mkdir()
    path.write_text(text)

    for use in (launch_counts.load, lambda: launch_counts.add("firefox")):
        with pytest.raises(ValueError) as error:
            use()
        assert "launches.toml" in f"{error.value} {getattr(error.value, '__notes__', '')}"
    assert path.read_text() == text
