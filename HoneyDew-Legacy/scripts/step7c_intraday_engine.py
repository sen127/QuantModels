#!/usr/bin/env python3
"""Compatibility shim: route legacy Step7c entrypoint to fast v2 engine.

Heavy archived implementation is in:
HoneyDew-Legacy/data/archive/scripts/step7c_intraday_engine_full.py
"""

from __future__ import annotations

import runpy
from pathlib import Path


def main() -> int:
    target = Path(__file__).with_name("step7c_intraday_engine_fast.py")
    runpy.run_path(str(target), run_name="__main__")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
