#!/usr/bin/env python3
from pathlib import Path
import runpy

_TARGET = Path(__file__).resolve().parent / "research" / "backtests" / "step102_build_maturity_panel.py"
runpy.run_path(str(_TARGET), run_name="__main__")
