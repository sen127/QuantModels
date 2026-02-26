#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
cd "$ROOT_DIR"

if [[ $# -lt 2 ]]; then
  echo "Usage: run_gamma_backtest_quick.sh START_DATE END_DATE [FEE_RATE]"
  echo "Example: run_gamma_backtest_quick.sh 2025-09-15 2026-02-10 0.002"
  exit 1
fi

START_DATE="$1"
END_DATE="$2"
FEE_RATE="${3:-0.002}"

python3 HoneyDew/scripts/step100_eval_gamma_gate.py \
  --start-date "$START_DATE" \
  --end-date "$END_DATE" \
  --fee-rate "$FEE_RATE"

python3 HoneyDew/scripts/tools/build_consolidated_backtest_ledger.py

echo "Quick run complete."
echo "Updated ledger: HoneyDew/data/backtests/reports/consolidated_backtest_ledger.csv"
