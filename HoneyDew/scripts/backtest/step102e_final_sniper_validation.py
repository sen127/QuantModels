#!/usr/bin/env python3
from pathlib import Path
import runpy

_TARGET = Path(__file__).resolve().parent / "research" / "backtests" / "step102e_final_sniper_validation.py"
runpy.run_path(str(_TARGET), run_name="__main__")
