#!/usr/bin/env bash
# tuicc installer: get tuicc (or update it), make its virtualenv, install the
# tuicc command, then run `tuicc setup`. That asks the questions and connects
# tuicc with the WM, see contrib/setup.sh.
set -euo pipefail

REPO_URL="${TUICC_REPO_URL:-https://github.com/Lshika-linux/tuicc}"
INSTALL_DIR="${TUICC_INSTALL_DIR:-$HOME/.local/share/tuicc}"
BIN_DIR="$HOME/.local/bin"

bold() { printf '\033[1m%s\033[0m\n' "$1"; }
note() { printf '  %s\n' "$1"; }

for cmd in git python3; do
    command -v "$cmd" >/dev/null 2>&1 || {
        echo "Error: $cmd is required but not found on PATH." >&2
        exit 1
    }
done

# --- 1. Clone or update -----------------------------------------------

if [ -d "$INSTALL_DIR/.git" ]; then
    bold "tuicc already checked out at $INSTALL_DIR — pulling latest..."
    git -C "$INSTALL_DIR" pull --ff-only
elif [ -e "$INSTALL_DIR" ]; then
    echo "Error: $INSTALL_DIR exists and isn't a git checkout of tuicc." >&2
    echo "Move it aside, or set TUICC_INSTALL_DIR to a different path, and re-run." >&2
    exit 1
else
    bold "Cloning tuicc into $INSTALL_DIR..."
    git clone "$REPO_URL" "$INSTALL_DIR"
fi

# --- 2. Virtualenv + dependencies --------------------------------------

bold "Setting up virtualenv..."
python3 -m venv "$INSTALL_DIR/.venv"
"$INSTALL_DIR/.venv/bin/pip" install --quiet --upgrade pip
"$INSTALL_DIR/.venv/bin/pip" install --quiet -r "$INSTALL_DIR/requirements.txt"

# --- 3. The tuicc command ----------------------------------------------

# A link, so an update of the checkout also updates the command.
COMMAND_DST="$BIN_DIR/tuicc"
mkdir -p "$BIN_DIR"
COMMAND_LINK="$(readlink "$COMMAND_DST" || true)"
if { [ -e "$COMMAND_DST" ] || [ -L "$COMMAND_DST" ]; } && [[ "$COMMAND_LINK" != */contrib/tuicc ]]; then
    note "$COMMAND_DST exists and is not from tuicc, so it stays as it is."
    note "The tuicc command is $INSTALL_DIR/contrib/tuicc instead."
else
    ln -sfn "$INSTALL_DIR/contrib/tuicc" "$COMMAND_DST"
    bold "Installed the tuicc command to $COMMAND_DST."
    case ":$PATH:" in
        *":$BIN_DIR:"*) ;;
        *) note "$BIN_DIR is not on your PATH. Add it to use the command by its name." ;;
    esac
fi

# --- 4. The setup --------------------------------------------------------

echo
exec "$INSTALL_DIR/contrib/tuicc" setup
