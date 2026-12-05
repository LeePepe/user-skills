#!/usr/bin/env python3
"""Thin CLI shim delegating `skill_retro_probe.py` invocations to `skill_retro.py`."""
from __future__ import annotations

from pathlib import Path
import sys

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from skill_retro import main  # noqa: E402


if __name__ == "__main__":
    raise SystemExit(main())
