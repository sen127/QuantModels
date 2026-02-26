#!/usr/bin/env python3
from pathlib import Path
import runpy

_TARGET = Path(__file__).resolve().parent / "research" / "backtests" / "step110_build_gravity_phase_panel.py"
runpy.run_path(str(_TARGET), run_name="__main__")
