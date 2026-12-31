#!/usr/bin/env bash
# `tuicc setup`: connect tuicc with the WM. install.sh runs this too.
#
# It asks a few questions, writes ~/.config/tuicc/config.toml if there is
# none, installs the toggle script, and shows the lines for the WM config. It
# changes the WM config only after a yes.
#
# Answers come from /dev/tty, not from stdin. With `curl ... | bash` stdin is
# the script itself. The variables TUICC_WM, TUICC_WIFI_BACKEND,
# TUICC_TERMINAL, TUICC_KEYBIND, TUICC_FULLSCREEN and TUICC_WRITE_CONFIG
# answer a question in advance.
set -euo pipefail

SCRIPT="$(readlink -f "${BASH_SOURCE[0]}")"
INSTALL_DIR="$(cd "$(dirname "$SCRIPT")/.." && pwd)"
BIN_DIR="$HOME/.local/bin"
CONFIG_DIR="$HOME/.config/tuicc"
APP_ID="tuicc_scratch"
DEFAULT_KEYBIND='$mod+Tab'

bold() { printf '\033[1m%s\033[0m\n' "$1"; }
note() { printf '  %s\n' "$1"; }
fail() { echo "Error: $1" >&2; exit 1; }

# Reads one line from the terminal into $REPLY. Without a terminal $REPLY is
# empty and CAN_ASK is false.
#
# printf shows the question, because `read -p` stays silent if bash started
# without a terminal on stdin.
ask() {
    REPLY=""
    CAN_ASK=false
    if : 2>/dev/null 9</dev/tty; then
        CAN_ASK=true
        exec 9</dev/tty
        printf '%s' "$1"
        read -r REPLY <&9 || true
        exec 9<&-
    fi
}

# Asks until the answer is one of the allowed ones.
# $1 = question, $2 = answer for a bare Enter (can be empty), $3... = allowed.
# Without a terminal the answer is $2.
ask_one_of() {
    local question="$1" default="$2" allowed
    shift 2
    while true; do
        ask "$question"
        REPLY="${REPLY:-$default}"
        REPLY="${REPLY,,}"
        for allowed in "$@"; do
            [ "$REPLY" = "$allowed" ] && return 0
        done
        [ "$CAN_ASK" = "true" ] || return 0
        echo "Please type one of these: $*"
    done
}

# --- 1. How to start tuicc ----------------------------------------------

# RUN has the words that start tuicc in a terminal. KEY_COMMAND is what the
# key runs.
#
# The paths go into files in the home folder, so they must stay correct after
# an update. A path in /nix/store does not. Thus a package uses the path of
# the command on PATH.
TOGGLE_DST="$BIN_DIR/tuicc_toggle.py"
if [ -x "$INSTALL_DIR/.venv/bin/python" ]; then
    PACKAGED=false
    RUN=("$INSTALL_DIR/.venv/bin/python" "$INSTALL_DIR/main.py")
    KEY_COMMAND="$TOGGLE_DST"
elif [ -e "$INSTALL_DIR/.git" ]; then
    fail "$INSTALL_DIR has no .venv folder. Run install.sh, it makes one."
else
    PACKAGED=true
    KEY_COMMAND=""
    while IFS= read -r found; do
        case "$found" in /nix/store/*) continue ;; esac
        if [ "$found" -ef "$INSTALL_DIR/contrib/tuicc" ]; then
            KEY_COMMAND="$found"
            break
        fi
    done < <(type -aP tuicc || true)
    [ -n "$KEY_COMMAND" ] || fail "tuicc is not installed, this is only a temporary copy. Install the package first, then run: tuicc setup"
    RUN=("$KEY_COMMAND" run)
fi

# --- 2. The WM ------------------------------------------------------------

WM="${TUICC_WM:-}"
if [ -z "$WM" ]; then
    if [ -n "${SWAYSOCK:-}" ]; then
        WM="sway"
    elif [ -n "${I3SOCK:-}" ]; then
        WM="i3"
    elif pgrep -x sway >/dev/null 2>&1; then
        WM="sway"
    elif pgrep -x i3 >/dev/null 2>&1; then
        WM="i3"
    fi
fi

if [ -z "$WM" ]; then
    echo
    echo "Couldn't detect a running sway or i3 session (checked \$SWAYSOCK,"
    echo "\$I3SOCK, and running processes — this is normal if you're"
    echo "installing ahead of time, e.g. from a plain TTY)."
    ask_one_of "Which one will you use — sway or i3? " "" sway i3
    WM="$REPLY"
    [ -n "$WM" ] || fail "no terminal to ask in, and TUICC_WM isn't set. Try again with TUICC_WM=sway or TUICC_WM=i3."
fi
case "$WM" in
    sway|i3) ;;
    *) fail "expected 'sway' or 'i3', got '$WM'." ;;
esac
bold "WM: $WM"

# --- 3. The wifi backend --------------------------------------------------

# NetworkManager is first, because it can use iwd itself. Then both services
# run, and tuicc must talk to NetworkManager only.
detect_wifi_backend() {
    if systemctl is-active --quiet NetworkManager.service 2>/dev/null; then
        echo "networkmanager"
    elif systemctl is-active --quiet iwd.service 2>/dev/null; then
        echo "iwd"
    else
        return 1
    fi
}

echo
WIFI_BACKEND="${TUICC_WIFI_BACKEND:-}"
if [ -z "$WIFI_BACKEND" ]; then
    DETECTED_WIFI_BACKEND="$(detect_wifi_backend || true)"
    if [ -n "$DETECTED_WIFI_BACKEND" ]; then
        ask_one_of "Wifi backend [detected: $DETECTED_WIFI_BACKEND — iwd/networkmanager]: " "$DETECTED_WIFI_BACKEND" iwd networkmanager
    else
        note "Couldn't detect a running iwd or NetworkManager service (checked"
        note "systemctl is-active — normal if you're installing ahead of time)."
        ask_one_of "Wifi backend [default: iwd — iwd/networkmanager]: " iwd iwd networkmanager
    fi
    WIFI_BACKEND="$REPLY"
fi
case "$WIFI_BACKEND" in
    iwd|networkmanager) ;;
    *) fail "expected 'iwd' or 'networkmanager', got '$WIFI_BACKEND'." ;;
esac
bold "Wifi backend: $WIFI_BACKEND"

# --- 4. The terminal ------------------------------------------------------

# Each terminal has its own option for the app_id or the class. The WM rules
# below find the window by it.
KNOWN_TERMINALS="kitty alacritty foot wezterm-gui wezterm xterm urxvt"

detect_terminal() {
    local pid=$$ hops=0 comm
    while [ "$pid" != "1" ] && [ "$hops" -lt 12 ]; do
        comm=$(ps -o comm= -p "$pid" 2>/dev/null || true)
        for known in $KNOWN_TERMINALS; do
            [ "$comm" = "$known" ] && { echo "$known"; return 0; }
        done
        pid=$(ps -o ppid= -p "$pid" 2>/dev/null | tr -d ' ')
        [ -z "$pid" ] && break
        hops=$((hops + 1))
    done
    return 1
}

# Prints the start command as a Python list for the toggle script.
launch_cmd_for() {
    local words word list=""
    case "$1" in
        kitty) words=(kitty --app-id "$APP_ID" -e) ;;
        alacritty) words=(alacritty --class "$APP_ID" -e) ;;
        foot) words=(foot "--app-id=$APP_ID") ;;
        wezterm|wezterm-gui) words=(wezterm start --class "$APP_ID" --) ;;
        xterm) words=(xterm -class "$APP_ID" -e) ;;
        urxvt|rxvt-unicode) words=(urxvt -name "$APP_ID" -e) ;;
        *) return 1 ;;
    esac
    for word in "${words[@]}" "${RUN[@]}"; do
        list="$list, \"$word\""
    done
    printf '[%s]' "${list#, }"
}

DETECTED_TERMINAL="$(detect_terminal || true)"
echo
if [ -n "${TUICC_TERMINAL:-}" ]; then
    TERMINAL="$TUICC_TERMINAL"
elif [ -n "$DETECTED_TERMINAL" ]; then
    ask "Terminal to launch tuicc in [detected: $DETECTED_TERMINAL]: "
    TERMINAL="${REPLY:-$DETECTED_TERMINAL}"
else
    echo "Couldn't detect a known terminal in your process tree."
    echo "Known: $KNOWN_TERMINALS"
    ask "Terminal to launch tuicc in: "
    TERMINAL="$REPLY"
fi

LAUNCH_CMD=""
while [ -n "$TERMINAL" ] && ! LAUNCH_CMD="$(launch_cmd_for "$TERMINAL")"; do
    echo "'$TERMINAL' isn't in the known list ($KNOWN_TERMINALS)."
    ask "Pick one of those, or press Enter to skip and edit LAUNCH_CMD by hand later: "
    TERMINAL="$REPLY"
done
bold "Terminal: ${TERMINAL:-(none — toggle script needs manual LAUNCH_CMD)}"

# --- 5. The key -----------------------------------------------------------

echo
KEYBIND="${TUICC_KEYBIND:-}"
if [ -z "$KEYBIND" ]; then
    ask "Keybind to summon/dismiss/focus tuicc [default: $DEFAULT_KEYBIND]: "
    KEYBIND="${REPLY:-$DEFAULT_KEYBIND}"
fi

# --- 6. Fullscreen --------------------------------------------------------

echo
FULLSCREEN_ANSWER="${TUICC_FULLSCREEN:-}"
if [ -z "$FULLSCREEN_ANSWER" ]; then
    ask "Show tuicc fullscreen instead of a floating window? [Y/n]: "
    FULLSCREEN_ANSWER="$REPLY"
fi
case "$FULLSCREEN_ANSWER" in
    n|N|no|No) FULLSCREEN_ONLY=false ;;
    *) FULLSCREEN_ONLY=true ;;
esac
bold "Fullscreen: $FULLSCREEN_ONLY"

# --- 7. config.toml -------------------------------------------------------

mkdir -p "$CONFIG_DIR"
CONFIG="$CONFIG_DIR/config.toml"
DEFAULTS="$INSTALL_DIR/src/tuicc/defaults/config.toml"
# tuicc makes this file itself if it starts before the setup. As long as the
# user has not changed it, there is nothing to keep.
if [ -f "$CONFIG" ] && ! cmp -s "$CONFIG" "$DEFAULTS"; then
    bold "$CONFIG already exists — leaving it untouched."
    note "Make sure [wm] provider = \"$WM\", self_app_id = \"$APP_ID\","
    note "fullscreen_only = $FULLSCREEN_ONLY, and [network] wifi_backend ="
    note "\"$WIFI_BACKEND\" are set there yourself if you want the race-free"
    note "marking, fullscreen behavior, and wifi backend chosen here."
else
    bold "Seeding $CONFIG (provider=$WM, self_app_id=$APP_ID, fullscreen_only=$FULLSCREEN_ONLY, wifi_backend=$WIFI_BACKEND)..."
    EDITS=(
        -e "s/^provider = .*/provider = \"$WM\"/"
        -e "s/^self_app_id = .*/self_app_id = \"$APP_ID\"/"
        -e "s/^fullscreen_only = .*/fullscreen_only = $FULLSCREEN_ONLY/"
        -e "s/^wifi_backend = \"[^\"]*\"/wifi_backend = \"$WIFI_BACKEND\"/"
    )
    if [ "$WM" = "i3" ]; then
        EDITS+=(
            -e 's/^command = "swaylock"$/command = "i3lock"/'
            -e 's/^command = "swaymsg exit"$/command = "i3-msg exit"/'
        )
    fi
    # Not cp: the file of a package can be read-only, and cp keeps that.
    sed "${EDITS[@]}" "$DEFAULTS" > "$CONFIG"
    if [ "$WM" = "i3" ]; then
        note "Swapped power-menu Lock/Logout for i3lock/i3-msg exit (the"
        note "packaged defaults assume sway) — edit config.toml if you use"
        note "a different locker."
    fi
fi

# --- 8. The toggle script -------------------------------------------------

mkdir -p "$BIN_DIR"
bold "Installing toggle script to $TOGGLE_DST..."
if [ "$PACKAGED" = "true" ]; then
    EDITS=(-e '/^TUICC_MAIN = /d')
else
    EDITS=(-e "s#^TUICC_MAIN = .*#TUICC_MAIN = \"$INSTALL_DIR/main.py\"#")
fi
EDITS+=(-e "s#^LAUNCH_CMD = .*#LAUNCH_CMD = ${LAUNCH_CMD:-$(launch_cmd_for kitty)}#")
sed "${EDITS[@]}" "$INSTALL_DIR/contrib/$WM/tuicc_toggle.py" > "$TOGGLE_DST"
chmod +x "$TOGGLE_DST"
if [ -z "$LAUNCH_CMD" ]; then
    note "LAUNCH_CMD in $TOGGLE_DST is an example for kitty — edit it by hand before using this script."
fi

# --- 9. The lines for the WM config ---------------------------------------

# One rule for each action: in one rule with commas the window is not
# fullscreen, see CLAUDE/NOTES/wm-quirks.md.
#
# The position and the size come before fullscreen. If tuicc loses fullscreen
# for a moment, it then keeps its size.
if [ "$FULLSCREEN_ONLY" = "true" ]; then
    FLOAT_ACTIONS=("floating enable" "move position 0 0" "resize set 100 ppt 100 ppt" "fullscreen enable")
else
    FLOAT_ACTIONS=("floating enable")
fi

# urxvt can't set its class (it is always "URxvt"), only its instance.
case "$TERMINAL" in
    urxvt|rxvt-unicode) CRITERIA=(instance) ;;
    *) if [ "$WM" = "sway" ]; then CRITERIA=(app_id class); else CRITERIA=(class); fi ;;
esac

BLOCK="# tuicc (added by tuicc setup)"$'\n'
for action in "${FLOAT_ACTIONS[@]}"; do
    for criterion in "${CRITERIA[@]}"; do
        BLOCK="${BLOCK}for_window [$criterion=\"$APP_ID\"] $action"$'\n'
    done
done
if [ "$WM" = "sway" ]; then
    BLOCK="${BLOCK}bindsym $KEYBIND exec $KEY_COMMAND"
else
    BLOCK="${BLOCK}bindsym $KEYBIND exec --no-startup-id $KEY_COMMAND"
fi

WM_CONFIG="$HOME/.config/$WM/config"
if [ "$WM" = "i3" ] && [ ! -e "$WM_CONFIG" ] && [ -e "$HOME/.i3/config" ]; then
    WM_CONFIG="$HOME/.i3/config"
fi

echo
bold "WM config block for $WM_CONFIG:"
echo
echo "$BLOCK"
echo

# --- 10. Write them, but only after a yes ---------------------------------

if [ ! -e "$WM_CONFIG" ]; then
    # A new file with only these lines would replace the config that the WM
    # uses now, and all other keys would stop working.
    note "$WM_CONFIG doesn't exist, so nothing was written."
    note "Paste the block above into the config your $WM uses and reload $WM."
elif [ ! -w "$WM_CONFIG" ]; then
    note "$WM_CONFIG is read-only, so nothing was written."
    note "Add the block above where that file is made (for example home-manager)."
elif grep -qF "$APP_ID" "$WM_CONFIG"; then
    bold "$WM_CONFIG already mentions '$APP_ID' — not appending again."
    note "Compare it with the block above."
else
    WRITE_ANSWER="${TUICC_WRITE_CONFIG:-}"
    if [ -z "$WRITE_ANSWER" ]; then
        ask "Append this block to $WM_CONFIG and reload $WM now? [y/N]: "
        WRITE_ANSWER="$REPLY"
    fi
    case "$WRITE_ANSWER" in
        y|Y|yes|Yes)
            printf '\n%s\n' "$BLOCK" >> "$WM_CONFIG"
            bold "Appended to $WM_CONFIG."
            if [ "$WM" = "sway" ] && [ -n "${SWAYSOCK:-}" ]; then
                swaymsg reload >/dev/null
                bold "sway reloaded — no manual reload needed."
            elif [ "$WM" = "i3" ] && [ -n "${I3SOCK:-}" ]; then
                i3-msg reload >/dev/null
                bold "i3 reloaded — no manual reload needed."
            else
                note "Not currently inside a live $WM session, so it wasn't reloaded —"
                note "it'll take effect next time $WM starts, or run '$WM reload' yourself."
            fi
            ;;
        *)
            note "Not written — paste the block above into $WM_CONFIG and reload"
            note "$WM yourself whenever you're ready."
            ;;
    esac
fi

echo
if ! command -v cava >/dev/null 2>&1; then
    note "Optional: install 'cava' (your distro's package manager) for the"
    note "media module's audio visualizer — tuicc works fully without it."
fi

echo
bold "Done. Press $KEYBIND (after reloading, if you pasted it by hand) to summon tuicc."
if [ "$PACKAGED" = "false" ]; then
    note "tuicc update gets the newest version, tuicc uninstall removes it."
fi
