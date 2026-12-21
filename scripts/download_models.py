#!/usr/bin/env python3
"""Download / verify the speech models (thin wrapper around live_transcriber.model_download)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from live_transcriber.model_download import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
