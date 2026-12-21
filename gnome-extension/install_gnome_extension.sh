#!/usr/bin/env bash
# Install (or remove) the Live Transcriber Helper GNOME Shell extension.
#
#   bash gnome-extension/install_gnome_extension.sh             # install + enable
#   bash gnome-extension/install_gnome_extension.sh --uninstall # remove
#
# Works on GNOME 45-49 (Debian 13 "trixie" ships GNOME 48) on Wayland or X11.
set -euo pipefail

UUID="live-transcriber-helper@local"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC="$SCRIPT_DIR/$UUID"
DEST="$HOME/.local/share/gnome-shell/extensions/$UUID"

if [[ "${1:-}" == "--uninstall" ]]; then
    if command -v gnome-extensions >/dev/null 2>&1; then
        gnome-extensions disable "$UUID" >/dev/null 2>&1 || true
    fi
    rm -rf "$DEST"
    echo "Removed $UUID from $DEST"
    echo "Log out and back in to finish."
    exit 0
fi

command -v gnome-shell >/dev/null 2>&1 || { echo "ERROR: gnome-shell not found - this helper is for GNOME desktops." >&2; exit 1; }
[[ -f "$SRC/metadata.json" && -f "$SRC/extension.js" ]] || { echo "ERROR: extension files missing in $SRC" >&2; exit 1; }

if ! command -v glib-compile-schemas >/dev/null 2>&1; then
    echo "ERROR: glib-compile-schemas not found. Install it first:  sudo apt install libglib2.0-bin" >&2
    exit 1
fi

echo "Installing $UUID -> $DEST"
rm -rf "$DEST"
mkdir -p "$(dirname "$DEST")"
cp -r "$SRC" "$DEST"

# Compile the GSettings schema that defines the global hotkeys
glib-compile-schemas "$DEST/schemas"
echo "  compiled settings schema"

SHELL_VER="$(gnome-shell --version 2>/dev/null | grep -oE '[0-9]+' | head -1 || echo '?')"
SESSION="${XDG_SESSION_TYPE:-unknown}"
echo "  detected GNOME Shell $SHELL_VER, session type: $SESSION"

if command -v gnome-extensions >/dev/null 2>&1; then
    if gnome-extensions enable "$UUID" 2>/dev/null; then
        echo "  extension enabled"
    else
        echo "  NOTE: the extension could not be enabled automatically."
    fi
fi

echo
echo "Done. Now:"
if [[ "$SESSION" == "wayland" ]]; then
    echo "  1) Log out and log back in (GNOME Wayland only loads newly installed extensions at login)."
    echo "  2) Check it is active:   gnome-extensions info $UUID   -> State: ENABLED"
else
    echo "  1) Press Alt+F2, type 'r' and press Enter (X11), or log out and back in."
    echo "  2) Check it is active:   gnome-extensions info $UUID   -> State: ENABLED"
fi
echo "  3) Start the app:        live-transcriber    (or: python main.py)"
echo
echo "The app detects the helper automatically on GNOME Wayland and then uses it for"
echo "always-on-top, exact positioning and the global hotkeys:"
echo "  Ctrl+Shift+B  toggle caption background (card / text-only)"
echo "  Ctrl+Shift+=  larger subtitles        Ctrl+Shift+-  smaller subtitles"
echo "  Ctrl+Shift+H  show / hide the overlay"
echo "To change the hotkeys:  gnome-extensions help $UUID  (or use dconf-editor on"
echo "/org/gnome/shell/extensions/live-transcriber-helper/)."
