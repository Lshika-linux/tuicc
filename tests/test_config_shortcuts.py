"""Tests for config.py's global_shortcuts: built from power_menu.action
entries with a shortcut set, with a hard collision check against both
each other and [navigation.keys].

Exercises the real load_config() end to end (via a temp user config +
preset), rather than re-testing the collision algorithm in isolation,
so a change to load_config()'s wiring would actually be caught here.
"""

import tomllib

import pytest

import tuicc.config as config_module
from tuicc.config import load_config
from tuicc.keybinds import resolve_key


BASE_TOML = """
[layout]
preset = 1

[navigation]
tab_order = "columns_first"
vim_mode = false

[navigation.keys]
left = "Left"
right = "Right"
up = "Up"
down = "Down"
tab = "Tab"
previous = "Shift+Tab"
confirm = "Enter"

[wm]
provider = "sway"
total_workspaces = 10

[theme]
background = "inherit"
border = "white"
border_selected = "white"
text = "white"
accent = "cyan"
selected = "blue"
warning = "yellow"
urgent = "red"

[[quick_actions.action]]
label = "test"
icon = ""
command = "true"
confirm = false

{power_menu_block}

[rwb]
time_format = "%H:%M:%S"
date_format = "%a"

[title_condense]
terminal_apps = []
browser_apps = []
browser_title_names = []

[network]
wifi_backend = "iwd"
bluetooth_backend = "bluez"
"""

PRESET_TOML = """
[[box]]
name = "sidebar"
x = 0.0
y = 0.0
w = 1.0
h = 1.0
"""


def _write_config(tmp_path, monkeypatch, power_menu_actions_toml):
    user_config = tmp_path / "config.toml"
    user_config.write_text(BASE_TOML.format(power_menu_block=power_menu_actions_toml))

    presets_dir = tmp_path / "presets"
    presets_dir.mkdir()
    (presets_dir / "1.toml").write_text(PRESET_TOML)

    monkeypatch.setattr(config_module, "USER_CONFIG_PATH", user_config)
    monkeypatch.setattr(config_module, "USER_PRESETS_DIR", presets_dir)


def _action_toml(label, shortcut=None, confirm=False):
    lines = [
        "[[power_menu.action]]",
        f'label = "{label}"',
        'icon = ""',
        'command = "true"',
        f"confirm = {str(confirm).lower()}",
    ]
    if shortcut is not None:
        lines.insert(2, f'shortcut = "{shortcut}"')
    return "\n".join(lines)


def test_shortcuts_resolve_to_correct_key_codes(tmp_path, monkeypatch):
    actions_toml = "\n\n".join([
        _action_toml("Lock", shortcut="Ctrl+L"),
        _action_toml("Logout", shortcut="Ctrl+O"),
    ])
    _write_config(tmp_path, monkeypatch, actions_toml)

    cfg = load_config()

    assert cfg.global_shortcuts[12] == {"target_kind": "power_action", "item_id": "power_menu:0"}
    assert cfg.global_shortcuts[15] == {"target_kind": "power_action", "item_id": "power_menu:1"}


def test_preset_override_wins_over_config_toml_value_without_persisting(tmp_path, monkeypatch):
    # preset_override is main.py's own auto-selected-by-grid-size
    # value (pick_preset_for_size()) — it must win for THIS load, but
    # config.toml's own [layout] preset line (still "1" here) must
    # stay untouched, since this is a session-only override, not a
    # standing preference change (see load_config()'s own docstring).
    actions_toml = _action_toml("Lock", shortcut=None)
    _write_config(tmp_path, monkeypatch, actions_toml)
    (tmp_path / "presets" / "2.toml").write_text(
        '[[box]]\nname = "override_box"\nx = 0.0\ny = 0.0\nw = 1.0\nh = 1.0\n'
    )

    cfg = load_config(preset_override=2)

    assert cfg.layout.boxes[0].name == "override_box"
    assert (tmp_path / "config.toml").read_text() == BASE_TOML.format(power_menu_block=actions_toml)


def test_self_app_id_and_return_to_origin_default_when_absent_from_wm_section(tmp_path, monkeypatch):
    # BASE_TOML's [wm] section has no self_app_id/return_to_origin keys
    # at all — load_config() must tolerate that (both are optional
    # fields within the otherwise-mandatory [wm] table), not KeyError.
    actions_toml = _action_toml("Lock", shortcut=None)
    _write_config(tmp_path, monkeypatch, actions_toml)

    cfg = load_config()

    assert cfg.self_app_id is None
    assert cfg.return_to_origin is False


def test_new_preset_keybind_defaults_to_f5_when_absent(tmp_path, monkeypatch):
    # BASE_TOML's [navigation.keys] predates new_preset entirely (same
    # sparse-on-purpose fixture as the self_app_id test above) — a real
    # existing user config.toml from before this key existed. Unlike
    # every other keybind (a bare KeyError at USE time, not load time,
    # is the norm — see config.py's own comment), new_preset gets a
    # narrow fallback specifically because it's newly added, so
    # load_config() must resolve it to "F5" rather than just omitting
    # it from cfg.keybinds.
    actions_toml = _action_toml("Lock", shortcut=None)
    _write_config(tmp_path, monkeypatch, actions_toml)

    cfg = load_config()

    assert cfg.keybinds["new_preset"] == resolve_key("F5")


def test_new_preset_keybind_respects_explicit_config_value(tmp_path, monkeypatch):
    user_config = tmp_path / "config.toml"
    user_config.write_text(
        BASE_TOML.replace('confirm = "Enter"', 'confirm = "Enter"\nnew_preset = "F9"').format(
            power_menu_block=_action_toml("Lock", shortcut=None)
        )
    )
    presets_dir = tmp_path / "presets"
    presets_dir.mkdir()
    (presets_dir / "1.toml").write_text(PRESET_TOML)
    monkeypatch.setattr(config_module, "USER_CONFIG_PATH", user_config)
    monkeypatch.setattr(config_module, "USER_PRESETS_DIR", presets_dir)

    cfg = load_config()

    assert cfg.keybinds["new_preset"] == resolve_key("F9")


def test_scan_keybind_defaults_to_s_when_absent(tmp_path, monkeypatch):
    # Same reasoning as test_new_preset_keybind_defaults_to_f5_when_absent
    # above — BASE_TOML's [navigation.keys] predates "scan" too (added
    # for connectivity.py's level-2 wifi/bluetooth browsing).
    actions_toml = _action_toml("Lock", shortcut=None)
    _write_config(tmp_path, monkeypatch, actions_toml)

    cfg = load_config()

    assert cfg.keybinds["scan"] == resolve_key("s")


def test_trust_keybind_defaults_to_t_when_absent(tmp_path, monkeypatch):
    # Same reasoning again, for every config.toml from before the key.
    _write_config(tmp_path, monkeypatch, _action_toml("Lock", shortcut=None))

    assert load_config().keybinds["bt_trust_toggle"] == resolve_key("t")


def test_keys_for_the_launch_target_when_absent(tmp_path, monkeypatch):
    _write_config(tmp_path, monkeypatch, _action_toml("Lock", shortcut=None))

    keybinds = load_config().keybinds

    assert (keybinds["launcher_previous_workspace"], keybinds["launcher_next_workspace"]) == (resolve_key("PgUp"), resolve_key("PgDn"))


def test_scan_keybind_respects_explicit_config_value(tmp_path, monkeypatch):
    user_config = tmp_path / "config.toml"
    user_config.write_text(
        BASE_TOML.replace('confirm = "Enter"', 'confirm = "Enter"\nscan = "r"').format(
            power_menu_block=_action_toml("Lock", shortcut=None)
        )
    )
    presets_dir = tmp_path / "presets"
    presets_dir.mkdir()
    (presets_dir / "1.toml").write_text(PRESET_TOML)
    monkeypatch.setattr(config_module, "USER_CONFIG_PATH", user_config)
    monkeypatch.setattr(config_module, "USER_PRESETS_DIR", presets_dir)

    cfg = load_config()

    assert cfg.keybinds["scan"] == resolve_key("r")


def test_cycle_theme_preset_keybind_defaults_to_f7_when_absent(tmp_path, monkeypatch):
    # Same reasoning as test_new_preset_keybind_defaults_to_f5_when_absent
    # above — BASE_TOML's [navigation.keys] predates "cycle_theme_preset"
    # too (added for the theme presets feature).
    actions_toml = _action_toml("Lock", shortcut=None)
    _write_config(tmp_path, monkeypatch, actions_toml)

    cfg = load_config()

    assert cfg.keybinds["cycle_theme_preset"] == resolve_key("F7")


def test_cycle_theme_preset_keybind_respects_explicit_config_value(tmp_path, monkeypatch):
    user_config = tmp_path / "config.toml"
    user_config.write_text(
        BASE_TOML.replace('confirm = "Enter"', 'confirm = "Enter"\ncycle_theme_preset = "F9"').format(
            power_menu_block=_action_toml("Lock", shortcut=None)
        )
    )
    presets_dir = tmp_path / "presets"
    presets_dir.mkdir()
    (presets_dir / "1.toml").write_text(PRESET_TOML)
    monkeypatch.setattr(config_module, "USER_CONFIG_PATH", user_config)
    monkeypatch.setattr(config_module, "USER_PRESETS_DIR", presets_dir)

    cfg = load_config()

    assert cfg.keybinds["cycle_theme_preset"] == resolve_key("F9")


def test_action_without_shortcut_is_not_in_global_shortcuts(tmp_path, monkeypatch):
    actions_toml = _action_toml("Lock", shortcut=None)
    _write_config(tmp_path, monkeypatch, actions_toml)

    cfg = load_config()

    assert cfg.global_shortcuts == {}
    assert cfg.power_menu_actions[0]["shortcut"] is None


def test_two_actions_with_same_shortcut_raises(tmp_path, monkeypatch):
    actions_toml = "\n\n".join([
        _action_toml("Lock", shortcut="Ctrl+L"),
        _action_toml("Launch", shortcut="Ctrl+L"),
    ])
    _write_config(tmp_path, monkeypatch, actions_toml)

    with pytest.raises(KeyError):
        load_config()


def test_shortcut_colliding_with_navigation_key_raises(tmp_path, monkeypatch):
    # "Enter" is already bound to [navigation.keys].confirm in BASE_TOML.
    actions_toml = _action_toml("Lock", shortcut="Enter")
    _write_config(tmp_path, monkeypatch, actions_toml)

    with pytest.raises(KeyError):
        load_config()


def test_invalid_shortcut_syntax_raises(tmp_path, monkeypatch):
    actions_toml = _action_toml("Lock", shortcut="Ctrl+1")
    _write_config(tmp_path, monkeypatch, actions_toml)

    with pytest.raises(ValueError):
        load_config()


# ---------- sysmon_blocks ----------
# _build_sysmon_blocks() itself is unit-tested directly against plain
# dicts in test_presets.py (same style as that file's own
# _build_control_toggles tests) — this one confirms load_config()'s
# own end-to-end wiring actually calls it and stores the result.

def test_sysmon_blocks_default_when_section_absent(tmp_path, monkeypatch):
    # [sysmon] is absent from BASE_TOML entirely — same "existing
    # config predating this section" case every other test above
    # already exercises for [wm]'s optional self_app_id/
    # return_to_origin keys.
    actions_toml = _action_toml("Lock", shortcut=None)
    _write_config(tmp_path, monkeypatch, actions_toml)

    cfg = load_config()

    assert cfg.sysmon_blocks == config_module.DEFAULT_SYSMON_BLOCKS


# ---------- sysmon_visible_slots / media_visible_slots ----------
# sysmon's window list and media's Now Playing/Output lists each get
# their own independent visible-row-count value.

def test_visible_slots_default_to_3_when_sections_absent(tmp_path, monkeypatch):
    # Neither [sysmon] nor [media] nor [connectivity] appear in
    # BASE_TOML at all.
    actions_toml = _action_toml("Lock", shortcut=None)
    _write_config(tmp_path, monkeypatch, actions_toml)

    cfg = load_config()

    assert cfg.sysmon_visible_slots == 3
    assert cfg.media_visible_slots == 3
    assert cfg.connectivity_visible_slots == 3


def test_visible_slots_read_from_config_when_present(tmp_path, monkeypatch):
    actions_toml = _action_toml("Lock", shortcut=None)
    user_config = tmp_path / "config.toml"
    user_config.write_text(
        BASE_TOML.format(power_menu_block=actions_toml)
        + "\n[sysmon]\nvisible_slots = 5\n\n[media]\nvisible_slots = 2\n\n[connectivity]\nvisible_slots = 4\n"
    )
    presets_dir = tmp_path / "presets"
    presets_dir.mkdir()
    (presets_dir / "1.toml").write_text(PRESET_TOML)
    monkeypatch.setattr(config_module, "USER_CONFIG_PATH", user_config)
    monkeypatch.setattr(config_module, "USER_PRESETS_DIR", presets_dir)

    cfg = load_config()

    assert cfg.sysmon_visible_slots == 5
    assert cfg.media_visible_slots == 2
    assert cfg.connectivity_visible_slots == 4


def test_sysmon_visible_slots_independent_of_sysmon_blocks(tmp_path, monkeypatch):
    # [sysmon] can set visible_slots without needing any [[block]]
    # entries at all — the two are unrelated keys under the same table,
    # and _build_sysmon_blocks() must still fall back to the packaged
    # block layout.
    actions_toml = _action_toml("Lock", shortcut=None)
    user_config = tmp_path / "config.toml"
    user_config.write_text(BASE_TOML.format(power_menu_block=actions_toml) + "\n[sysmon]\nvisible_slots = 7\n")
    presets_dir = tmp_path / "presets"
    presets_dir.mkdir()
    (presets_dir / "1.toml").write_text(PRESET_TOML)
    monkeypatch.setattr(config_module, "USER_CONFIG_PATH", user_config)
    monkeypatch.setattr(config_module, "USER_PRESETS_DIR", presets_dir)

    cfg = load_config()

    assert cfg.sysmon_visible_slots == 7
    assert cfg.sysmon_blocks == config_module.DEFAULT_SYSMON_BLOCKS


# ---------- [launcher] terminal_command ----------

def _load_with_extra(tmp_path, monkeypatch, extra_toml):
    _write_config(tmp_path, monkeypatch, _action_toml("Lock", shortcut=None))
    user_config = tmp_path / "config.toml"
    user_config.write_text(user_config.read_text() + extra_toml)
    return load_config()


def test_terminal_command_is_empty_when_the_section_is_absent(tmp_path, monkeypatch):
    # A config.toml from before the key existed has to keep loading.
    assert _load_with_extra(tmp_path, monkeypatch, "").launcher_terminal_command == ""


def test_terminal_command_is_read_from_config(tmp_path, monkeypatch):
    cfg = _load_with_extra(tmp_path, monkeypatch, '\n[launcher]\nterminal_command = "gnome-terminal --"\n')
    assert cfg.launcher_terminal_command == "gnome-terminal --"


def test_a_terminal_command_that_cannot_be_split_is_refused_at_load_time(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="terminal_command"):
        _load_with_extra(tmp_path, monkeypatch, "\n[launcher]\nterminal_command = \"foot -T 'my\"\n")


@pytest.mark.parametrize("extra, expected", [
    ("", True),  # a config.toml from before the setting
    ("\n[launcher]\nmost_used_first = true\n", True),
    ("\n[launcher]\nmost_used_first = false\n", False),
])
def test_the_most_used_apps_come_first_unless_that_is_turned_off(tmp_path, monkeypatch, extra, expected):
    assert _load_with_extra(tmp_path, monkeypatch, extra).launcher_most_used_first is expected


def test_a_word_instead_of_true_or_false_is_refused_at_load_time(tmp_path, monkeypatch):
    # "false" would count as true.
    with pytest.raises(ValueError, match="most_used_first"):
        _load_with_extra(tmp_path, monkeypatch, '\n[launcher]\nmost_used_first = "false"\n')


# ---------- [logs] delete_after_days ----------

def test_logs_are_deleted_after_30_days_when_the_section_is_absent(tmp_path, monkeypatch):
    assert _load_with_extra(tmp_path, monkeypatch, "").delete_logs_after_days == 30


@pytest.mark.parametrize("days", [0, 1, 365])
def test_the_number_of_days_is_read_from_config(tmp_path, monkeypatch, days):
    assert _load_with_extra(tmp_path, monkeypatch, f"\n[logs]\ndelete_after_days = {days}\n").delete_logs_after_days == days


@pytest.mark.parametrize("days", ["-1", "true", "false", "0.5", "nan", '"30"', "[30]"])
def test_anything_but_a_number_of_days_is_refused_at_load_time(tmp_path, monkeypatch, days):
    # A misread one would cost files.
    with pytest.raises(ValueError, match="delete_after_days"):
        _load_with_extra(tmp_path, monkeypatch, f"\n[logs]\ndelete_after_days = {days}\n")


# ---------- which file is wrong ----------

@pytest.mark.parametrize("file, content, reason", [
    ("config.toml", "[layout]\npreset = one\n", tomllib.TOMLDecodeError),
    ("config.toml", "[theme]\naccent = 'cyan'\n", KeyError),  # nothing but a theme
    ("presets/1.toml", "[[box]]\nname = sidebar\n", tomllib.TOMLDecodeError),
    ("presets/1.toml", "[[box]]\nname = 'sidebar'\nx = 0.0\nw = 1.0\nh = 1.0\n", KeyError),
    ("presets/1.toml", "[[box]]\nname = 'sidebar'\nx = 0.0\ny = 0.0\nh = 1.0\n", ValueError),
])
def test_an_error_in_a_settings_file_says_which_one(tmp_path, monkeypatch, file, content, reason):
    _write_config(tmp_path, monkeypatch, _action_toml("Lock"))
    (tmp_path / file).write_text(content)

    with pytest.raises(reason) as error:
        load_config()

    assert error.value.__notes__ == [f"in {tmp_path / file}"]
