#!/usr/bin/env bash
# Start Live Audio Transcriber from the project folder.
# Uses the synced .venv when present (fast path), otherwise falls back to `uv run`.
cd "$(dirname "$0")"
if [[ -x .venv/bin/python ]]; then
    exec .venv/bin/python main.py "$@"
elif command -v uv >/dev/null 2>&1; then
    exec uv run --locked python main.py "$@"
else
    echo "No environment found. Run:  bash scripts/setup.sh" >&2
    exit 1
fi
