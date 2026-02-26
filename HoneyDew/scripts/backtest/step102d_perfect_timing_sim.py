#!/usr/bin/env python3
from pathlib import Path
import runpy

_TARGET = Path(__file__).resolve().parent / "research" / "backtests" / "step102d_perfect_timing_sim.py"
runpy.run_path(str(_TARGET), run_name="__main__")
