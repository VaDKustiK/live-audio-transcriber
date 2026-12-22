#!/usr/bin/env bash
# Build the Linux bundle: dist/LiveTranscriber/LiveTranscriber
#   bash scripts/build_linux.sh
# Requires the project environment (run scripts/setup.sh first); PyInstaller is
# part of the uv dev dependency group and is synced automatically.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
PY="$ROOT/.venv/bin/python"

if command -v uv >/dev/null 2>&1; then
    uv sync --locked
elif [[ ! -x "$PY" ]]; then
    echo "Run scripts/setup.sh first (no .venv and no uv found)"; exit 1
fi
[[ -x "$PY" ]] || { echo "No .venv found after sync"; exit 1; }
"$PY" -c "import PyInstaller" 2>/dev/null || "$PY" -m pip install --upgrade pyinstaller >/dev/null

echo "-- building bundle with PyInstaller ..."
"$PY" -m PyInstaller --noconfirm --clean live_transcriber.spec

OUT="$ROOT/dist/LiveTranscriber"
if [[ -d "$ROOT/models/sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8" ]]; then
    echo "-- copying models into the bundle ..."
    rm -rf "$OUT/models"
    cp -r "$ROOT/models" "$OUT/models"
fi

# Desktop entry (icon copied next to the binary so the launcher finds it)
cp "$ROOT/live_transcriber/assets/appicon.png" "$OUT/appicon.png"
cp "$ROOT/LICENSE" "$OUT/LICENSE"
cp "$ROOT/README.md" "$OUT/README.md"
cp "$ROOT/THIRD_PARTY_NOTICES.md" "$OUT/THIRD_PARTY_NOTICES.md"
rm -rf "$OUT/gnome-extension"
cp -r "$ROOT/gnome-extension" "$OUT/gnome-extension"
cat > "$OUT/live-transcriber.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Live Audio Transcriber
Comment=Offline real-time multilingual meeting subtitles
Exec=sh -c 'cd "\$(dirname "%k")" && exec ./LiveTranscriber'
Icon=audio-input-microphone
Terminal=false
Categories=AudioVideo;Audio;Utility;
StartupNotify=false
EOF

echo
echo "Done: $OUT/LiveTranscriber"
echo "If the bundle has no models folder, the app offers to download them on first start"
echo "(or run once from a terminal:  $OUT/LiveTranscriber --download-models)"
echo "GNOME Wayland: install the helper extension with  bash gnome-extension/install_gnome_extension.sh"
