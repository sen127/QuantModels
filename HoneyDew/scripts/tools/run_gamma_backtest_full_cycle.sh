#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
cd "$ROOT_DIR"

usage() {
  cat <<'EOF'
Usage:
  run_gamma_backtest_full_cycle.sh \
    --start-date YYYY-MM-DD \
    --end-date YYYY-MM-DD \
    [--signals PATH] \
    [--ohlcv-root PATH] \
    [--pit-root PATH] \
    [--fee DECIMAL] \
    [--horizon N] \
    [--max-lag N] \
    [--max-hold N] \
    [--tag RUN_TAG]

Defaults:
  --signals     HoneyDew/data/signals/step5b_enriched_history.parquet
  --ohlcv-root  market_data/processed/tiingo/daily
  --pit-root    HoneyDew/data/features/pit
  --fee         0.002
  --horizon     15
  --max-lag     5
  --max-hold    15
  --tag         gamma_fix_<YYYYMMDD_HHMMSS>
EOF
}

START_DATE=""
END_DATE=""
SIGNALS_PATH="HoneyDew/data/signals/step5b_enriched_history.parquet"
OHLCV_ROOT="market_data/processed/tiingo/daily"
PIT_ROOT="HoneyDew/data/features/pit"
FEE="0.002"
HORIZON="15"
MAX_LAG="5"
MAX_HOLD="15"
RUN_TAG="gamma_fix_$(date +%Y%m%d_%H%M%S)"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --start-date) START_DATE="$2"; shift 2 ;;
    --end-date) END_DATE="$2"; shift 2 ;;
    --signals) SIGNALS_PATH="$2"; shift 2 ;;
    --ohlcv-root) OHLCV_ROOT="$2"; shift 2 ;;
    --pit-root) PIT_ROOT="$2"; shift 2 ;;
    --fee) FEE="$2"; shift 2 ;;
    --horizon) HORIZON="$2"; shift 2 ;;
    --max-lag) MAX_LAG="$2"; shift 2 ;;
    --max-hold) MAX_HOLD="$2"; shift 2 ;;
    --tag) RUN_TAG="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown arg: $1"; usage; exit 1 ;;
  esac
done

if [[ -z "$START_DATE" || -z "$END_DATE" ]]; then
  echo "ERROR: --start-date and --end-date are required"
  usage
  exit 1
fi

OUT_ROOT="HoneyDew/data/backtests/maturity/${RUN_TAG}"
ANALYSIS_ALL_DIR="${OUT_ROOT}/analysis_all"
ANALYSIS_LONG_DIR="${OUT_ROOT}/analysis_long"
PHASE_RELAXED_DIR="${OUT_ROOT}/phase_gamma_relaxed"
PHASE_STRICT_DIR="${OUT_ROOT}/phase_gamma_strict"

mkdir -p "$OUT_ROOT" "$ANALYSIS_ALL_DIR" "$ANALYSIS_LONG_DIR" "$PHASE_RELAXED_DIR" "$PHASE_STRICT_DIR"

echo "[1/9] Step100 intraday gamma-gate backtest (${START_DATE} -> ${END_DATE})"
python3 HoneyDew/scripts/step100_eval_gamma_gate.py \
  --start-date "$START_DATE" \
  --end-date "$END_DATE" \
  --fee-rate "$FEE"

echo "[2/9] Step102 maturity panel (all entry signals)"
python3 HoneyDew/scripts/step102_build_maturity_panel.py \
  --signals "$SIGNALS_PATH" \
  --ohlcv-root "$OHLCV_ROOT" \
  --pit-root "$PIT_ROOT" \
  --output "${OUT_ROOT}/maturity_panel_all.parquet" \
  --horizon "$HORIZON" \
  --fee "$FEE"

echo "[3/9] Step102 maturity panel (gamma eligible only)"
python3 HoneyDew/scripts/step102_build_maturity_panel.py \
  --signals "$SIGNALS_PATH" \
  --ohlcv-root "$OHLCV_ROOT" \
  --pit-root "$PIT_ROOT" \
  --output "${OUT_ROOT}/maturity_panel_gamma_relaxed.parquet" \
  --horizon "$HORIZON" \
  --fee "$FEE" \
  --gamma-eligible-only

echo "[4/9] Step103 analysis (all)"
python3 HoneyDew/scripts/step103_analyze_maturity_curves.py \
  --panel "${OUT_ROOT}/maturity_panel_all.parquet" \
  --output-dir "$ANALYSIS_ALL_DIR" \
  --max-lag "$MAX_LAG" \
  --max-hold "$MAX_HOLD" \
  --fee "$FEE"

echo "[5/9] Step103 analysis (long-only)"
python3 HoneyDew/scripts/step103_analyze_maturity_curves.py \
  --panel "${OUT_ROOT}/maturity_panel_all.parquet" \
  --output-dir "$ANALYSIS_LONG_DIR" \
  --max-lag "$MAX_LAG" \
  --max-hold "$MAX_HOLD" \
  --fee "$FEE" \
  --long-only

echo "[6/11] Step108 peak analysis (gamma relaxed cohort=all)"
python3 HoneyDew/scripts/step108_gamma_peak_analysis.py \
  --panel "${OUT_ROOT}/maturity_panel_all.parquet" \
  --output-dir "$PHASE_RELAXED_DIR" \
  --cohort all

echo "[7/11] Step109 rule solver (gamma relaxed)"
python3 HoneyDew/scripts/step109_gamma_rule_solver.py \
  --reports-dir "$PHASE_RELAXED_DIR" \
  --meta-file "solver_run_meta.json"

echo "[8/11] Step108 peak analysis (gamma strict cohort=gamma_eligible)"
python3 HoneyDew/scripts/step108_gamma_peak_analysis.py \
  --panel "${OUT_ROOT}/maturity_panel_all.parquet" \
  --output-dir "$PHASE_STRICT_DIR" \
  --cohort gamma_eligible

echo "[9/11] Step109 rule solver (gamma strict: gamma eligible required)"
python3 HoneyDew/scripts/step109_gamma_rule_solver.py \
  --reports-dir "$PHASE_STRICT_DIR" \
  --require-gamma-eligible \
  --meta-file "solver_run_meta.json"

echo "[10/11] Step105 quant report (analysis_all)"
python3 HoneyDew/scripts/step105_generate_quant_report.py \
  --analysis-dir "$ANALYSIS_ALL_DIR" \
  --output "${OUT_ROOT}/research_report.html"

echo "[11/11] Refresh consolidated ledger"
python3 HoneyDew/scripts/tools/build_consolidated_backtest_ledger.py

echo
echo "DONE"
echo "Run tag: $RUN_TAG"
echo "Outputs: $OUT_ROOT"
echo "Consolidated ledger: HoneyDew/data/backtests/reports/consolidated_backtest_ledger.csv"
