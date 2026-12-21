#!/usr/bin/env bash
# One-shot setup for Live Audio Transcriber on Linux (Debian 13 "trixie" / GNOME).
#
#   1. checks the system libraries the app needs (audio capture + Qt's xcb plugin)
#   2. installs uv if it is missing (per-user, ~/.local/bin, no root needed)
#   3. syncs the locked environment from uv.lock - uv fetches Python 3.11+ itself
#      when the system has none
#   4. downloads and SHA-256-verifies the ONNX models (~490 MB)
#
#   bash scripts/setup.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

echo "== Live Audio Transcriber setup (Linux) =="

# ---- 1. System libraries (checked, never installed automatically) -----------------
need_apt=()
has_lib() { ldconfig -p 2>/dev/null | grep -q "$1"; }
for tool in parec pactl; do
    if ! command -v "$tool" >/dev/null 2>&1; then
        need_apt+=(pulseaudio-utils)
        break
    fi
done
for pair in \
    "libportaudio.so.2:libportaudio2" \
    "libxcb-cursor.so.0:libxcb-cursor0" \
    "libxcb-icccm.so.4:libxcb-icccm4" \
    "libxcb-image.so.0:libxcb-image0" \
    "libxcb-keysyms.so.1:libxcb-keysyms1" \
    "libxcb-render-util.so.0:libxcb-render-util0" \
    "libxcb-xkb.so.1:libxcb-xkb1" \
    "libxkbcommon-x11.so.0:libxkbcommon-x11-0" \
    "libEGL.so.1:libegl1" \
    "libGL.so.1:libgl1" \
    "libfontconfig.so.1:libfontconfig1" \
    "libdbus-1.so.3:libdbus-1-3" \
    "libX11-xcb.so.1:libx11-xcb1" \
    "libwayland-client.so.0:libwayland-client0" \
    "libwayland-cursor.so.0:libwayland-cursor0"; do
    lib="${pair%%:*}"
    pkg="${pair##*:}"
    has_lib "$lib" || need_apt+=("$pkg")
done
if [[ ${#need_apt[@]} -gt 0 ]]; then
    echo "NOTE: some system libraries are missing (system-audio capture, the microphone and/or Qt's xcb plugin need them)."
    echo "      Install them once with:"
    echo "        sudo apt install ${need_apt[*]}"
fi

# ---- 2. uv ---------------------------------------------------------------------------
if ! command -v uv >/dev/null 2>&1 && [[ -x "$HOME/.local/bin/uv" ]]; then
    export PATH="$HOME/.local/bin:$PATH"
fi
if ! command -v uv >/dev/null 2>&1; then
    echo "-- uv not found; installing it (official installer, per-user) ..."
    if command -v curl >/dev/null 2>&1; then
        curl -LsSf https://astral.sh/uv/install.sh | sh
    elif command -v wget >/dev/null 2>&1; then
        wget -qO- https://astral.sh/uv/install.sh | sh
    else
        echo "ERROR: uv is not installed and neither curl nor wget is available." >&2
        echo "       Install curl (sudo apt install curl) and re-run, or see https://docs.astral.sh/uv/" >&2
        exit 1
    fi
    export PATH="$HOME/.local/bin:$PATH"
fi
if ! command -v uv >/dev/null 2>&1; then
    echo "ERROR: uv installation failed - see https://docs.astral.sh/uv/getting-started/installation/" >&2
    exit 1
fi

# ---- 3. Environment -------------------------------------------------------------------
echo "-- uv $(uv --version | awk '{print $2}') - syncing the locked environment (Python 3.11+ is fetched by uv when missing) ..."
uv sync --locked
PYBIN="$ROOT/.venv/bin/python"
[[ -x "$PYBIN" ]] || { echo "ERROR: .venv was not created" >&2; exit 1; }

# ---- 4. Models --------------------------------------------------------------------------
echo "-- downloading / verifying ONNX models ..."
"$PYBIN" scripts/download_models.py

cat <<EOF

Setup complete.

  Start the app:          ./run.sh              (or: uv run live-transcriber)
  Self test:              uv run scripts/selftest.py
  Unit tests (dev):       uv run pytest
  GNOME Wayland helper:   bash gnome-extension/install_gnome_extension.sh
                          (then log out and back in; optional on X11, needed on Wayland)

The first start loads the Parakeet model (~3 s) and captures the default output monitor.
If the speech models are missing, the app offers to download them on first start.
Open Settings from the tray icon or by right-clicking the subtitle overlay.
EOF
