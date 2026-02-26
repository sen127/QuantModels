# WoodPecker

WoodPecker is a multi-engine stock selection and risk framework. It combines several alpha engines (VCP, PEAD/SUE, trend, RS momentum, insider activity, dilution risk) with market regime and liquidity filters, then produces daily signals, trade plans, and backtests.

**What it does**
- Builds a tradable universe with strict liquidity and risk filters.
- Computes multiple alpha engines and combines them.
- Applies market breadth, earnings blockers, and correlation controls.
- Produces daily signals and optional intraday timing via HoneyDew.

**Pipeline (high level)**
- Build universe and pull daily data.
- Compute features and scoring.
- Select WoodPecker candidates.
- Optional: pull intraday and apply HoneyDew timing.
- Create trade plans and backtests.

**Where to look**
- `WoodPecker/docs/blueprint/blueprint.md`
- `WoodPecker/docs/blueprint/file_structure.md`
- `docs/universal_data_spec.md` (repo-wide data layout)

**Key scripts**
- `WoodPecker/scripts/01_build_universe.py`
- `WoodPecker/scripts/02_pull_daily_bars.py`
- `WoodPecker/scripts/03_pull_fundamentals.py`
- `WoodPecker/scripts/04_build_features.py`
- `WoodPecker/scripts/05_woodpecker_select.py`
- `WoodPecker/scripts/07_honeydew_score.py`
- `WoodPecker/scripts/08_hybrid_controller.py`
- `WoodPecker/scripts/09_backtest.py`

**Outputs**
- CSVs and reports in `WoodPecker/data/outputs/`.
