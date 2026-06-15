#!/usr/bin/env bash
set -euo pipefail

# HoneyDew orchestrator (core + sniper)

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MARKET_DATA_DIR="$(cd "$ROOT_DIR/.." && pwd)/market_data"
ATS_DIR="$MARKET_DATA_DIR/raw/ats/finra"
PY="${PYTHON_BIN:-/usr/local/bin/python3}"

# Load project env file automatically (can be overridden with ENV_FILE).
ENV_FILE="${ENV_FILE:-$ROOT_DIR/../.env}"
if [ -f "$ENV_FILE" ]; then
  set -a
  # shellcheck disable=SC1090
  . "$ENV_FILE"
  set +a
fi

: "${QM_WORKERS:?QM_WORKERS must be set in .env}"
# Worker profile (safe defaults preserve existing behavior):
# - Step2/Step3 historically used 5
# - Step5 historically used QM_WORKERS
# - API-sensitive stages (Step5b/TI/Step97) historically used QM_WORKERS
QM_WORKERS_STEP2="${QM_WORKERS_STEP2:-5}"
QM_WORKERS_STEP3="${QM_WORKERS_STEP3:-5}"
QM_WORKERS_STEP5="${QM_WORKERS_STEP5:-${QM_WORKERS}}"
QM_WORKERS_API="${QM_WORKERS_API:-${QM_WORKERS}}"

NON_DAILY_SOURCE="${NON_DAILY_SOURCE:-alphavantage}"
NON_DAILY_SOURCE_LC="$(printf '%s' "$NON_DAILY_SOURCE" | tr '[:upper:]' '[:lower:]')"
if [ "$NON_DAILY_SOURCE_LC" != "alphavantage" ]; then
  echo "[run_all] forcing NON_DAILY_SOURCE=alphavantage (requested: $NON_DAILY_SOURCE)"
  NON_DAILY_SOURCE="alphavantage"
fi

RUN_DATE="$(date +%Y-%m-%d)"
RUN_HHMM="$(date +%H%M)"

# Paths
OUTPUTS_DIR="$ROOT_DIR/data/outputs"
CORE_OUT_DIR="$OUTPUTS_DIR/core"
SNIPER_OUT_DIR="$OUTPUTS_DIR/sniper/$RUN_HHMM"
STEP5B_HISTORY_PATH="$ROOT_DIR/data/signals/step5b_enriched_history.parquet"
STEP5B_ACTIVE_PATH="$ROOT_DIR/data/signals/step5b_enriched_recent30d.parquet"
STEP5B_ARCHIVE_PATH="$ROOT_DIR/data/signals/step5b_enriched_archive.parquet"
STEP5_UNIVERSE_LOG_PATH="$ROOT_DIR/data/signals/step5_universe_history.parquet"
FINAL_SIGNALS_COMBINED_CSV="$ROOT_DIR/data/signals/active_signals_combined.csv"
FINAL_SIGNALS_COMBINED_PARQUET="$ROOT_DIR/data/signals/active_signals_combined.parquet"
TAPE_DIR="$ROOT_DIR/data/tape"
TAPE_RECORDER="$ROOT_DIR/../utilities/record_step_artifacts.py"

# Minimal runtime switches (override in .env when needed)
RUN_CORE_BLOCK="${RUN_CORE_BLOCK:-1}"
RUN_SNIPER_BLOCK="${RUN_SNIPER_BLOCK:-1}"
RUN_STEP6="${RUN_STEP6:-0}"
RUN_STEP7="${RUN_STEP7:-1}"
RUN_STEP7_INTRADAY="${RUN_STEP7_INTRADAY:-0}"
RUN_STEP7_CORE_EMAIL="${RUN_STEP7_CORE_EMAIL:-1}"
RUN_STEP4_INTRADAY="${RUN_STEP4_INTRADAY:-0}"
RUN_STEP5B="${RUN_STEP5B:-0}"
RUN_STEP5_V6_GATE="${RUN_STEP5_V6_GATE:-1}"
RUN_STEP5_V6_AUX_OUTPUTS="${RUN_STEP5_V6_AUX_OUTPUTS:-0}"   # deprecated in core run; v6 aux sidecars are disabled
RUN_STEP5_SIGNALS_SIDECAR="${RUN_STEP5_SIGNALS_SIDECAR:-1}" # 0=skip step5_signals_* sidecars in prod core
STEP5_V6_NO_SHORT_CONVERT="${STEP5_V6_NO_SHORT_CONVERT:-0}"
STEP5_V6_SHORT_SUITE="${STEP5_V6_SHORT_SUITE:-v6.3hybrid}"
RUN_STEP5_V6_DYNAMIC_PRIORITY="${RUN_STEP5_V6_DYNAMIC_PRIORITY:-1}"
STEP5_V6_PRIORITY_JSON="${STEP5_V6_PRIORITY_JSON:-$ROOT_DIR/config/v6_dynamic_priority.json}"
STEP5_V6_PRIORITY_LOOKBACK_DAYS="${STEP5_V6_PRIORITY_LOOKBACK_DAYS:-35}"
STEP5_V6_PRIORITY_HALFLIFE_DAYS="${STEP5_V6_PRIORITY_HALFLIFE_DAYS:-20}"
STEP5_V6_PRIORITY_GAMMA="${STEP5_V6_PRIORITY_GAMMA:-0.75}"
STEP5_V6_PRIORITY_K="${STEP5_V6_PRIORITY_K:-30}"
STEP5_V6_PRIORITY_MAX_SHIFT="${STEP5_V6_PRIORITY_MAX_SHIFT:-2}"
STEP5_V6_PRIORITY_MIN_NEFF="${STEP5_V6_PRIORITY_MIN_NEFF:-8}"
STEP5_V6_PRIORITY_FREQUENCY="${STEP5_V6_PRIORITY_FREQUENCY:-always}" # always=rolling updates every run; weekly=once per ISO week
RUN_STEP_TI="${RUN_STEP_TI:-0}"
RUN_COMBINED_SIGNAL_LEDGER="${RUN_COMBINED_SIGNAL_LEDGER:-0}"
RUN_CORE_OUTPUT_MODE_SET="${RUN_CORE_OUTPUT_MODE+x}"
RUN_CORE_MINIMAL_OUTPUTS_SET="${RUN_CORE_MINIMAL_OUTPUTS+x}"
RUN_CORE_OUTPUT_MODE="${RUN_CORE_OUTPUT_MODE:-0}"            # 0=lean nightly outputs (default), 1=full step outputs
if [ -z "$RUN_CORE_OUTPUT_MODE_SET" ] && [ -n "$RUN_CORE_MINIMAL_OUTPUTS_SET" ]; then
  # Compatibility alias: allow RUN_CORE_MINIMAL_OUTPUTS to drive new output mode directly (0 lean, 1 full).
  RUN_CORE_OUTPUT_MODE="${RUN_CORE_MINIMAL_OUTPUTS}"
fi
if [ "$RUN_CORE_OUTPUT_MODE" != "0" ] && [ "$RUN_CORE_OUTPUT_MODE" != "1" ]; then
  echo "[run_all] WARN: invalid RUN_CORE_OUTPUT_MODE=$RUN_CORE_OUTPUT_MODE (expected 0|1); forcing 0 (lean)."
  RUN_CORE_OUTPUT_MODE=0
fi
RUN_CORE_MINIMAL_OUTPUTS=0
if [ "$RUN_CORE_OUTPUT_MODE" = "0" ]; then
  RUN_CORE_MINIMAL_OUTPUTS=1
fi
if [ "$RUN_STEP5_V6_AUX_OUTPUTS" = "1" ]; then
  echo "[run_all] INFO: RUN_STEP5_V6_AUX_OUTPUTS=1 is deprecated in core run and ignored (aux outputs disabled)."
fi
RUN_STEP5_V6_AUX_OUTPUTS=0
RUN_EARNINGS_CALENDAR_SYNC="${RUN_EARNINGS_CALENDAR_SYNC:-0}" # 1=pull AV earnings calendar once before Step5; default OFF (on-demand lookup)
EARNINGS_CALENDAR_HORIZON="${EARNINGS_CALENDAR_HORIZON:-12month}"
EARNINGS_STALE_DAYS="${EARNINGS_STALE_DAYS:-14}"
ATS_POSTGRES_SYNC_SCRIPT="$MARKET_DATA_DIR/scripts/postgres/ats_weekly.py"
EARNINGS_SYNC_SCRIPT="$MARKET_DATA_DIR/scripts/postgres/av_earnings_calendar_daily.py"
STEP97_WRITE_RAW="${STEP97_WRITE_RAW:-0}"  # 0=disable market_data/raw/options writes
RUN_ARCHIVE="${RUN_ARCHIVE:-0}"   # 1=archive outputs -> parquet after run
STEP97_USE_TI_FILTER="${STEP97_USE_TI_FILTER:-0}"  # 1=enable SMA/RSI filter for Step97 ticker build
STEP5_DIRECTION_MODEL="${STEP5_DIRECTION_MODEL:-factor_v4_tight}"
STEP5_FACTOR_V2_LONG_DRIFT_MIN="${STEP5_FACTOR_V2_LONG_DRIFT_MIN:-0.30}"
STEP5_FACTOR_V2_LONG_DRIFT_MAX="${STEP5_FACTOR_V2_LONG_DRIFT_MAX:-1.20}"
STEP5_FACTOR_V2_LONG_BIAS_MIN="${STEP5_FACTOR_V2_LONG_BIAS_MIN:-0.10}"
STEP5_FACTOR_V2_LONG_BIAS_MAX="${STEP5_FACTOR_V2_LONG_BIAS_MAX:-0.40}"
STEP5_FACTOR_V2_LONG_RET20_MIN="${STEP5_FACTOR_V2_LONG_RET20_MIN:-0.01}"
STEP5_FACTOR_V2_LONG_RET20_MAX="${STEP5_FACTOR_V2_LONG_RET20_MAX:-0.25}"
STEP5_FACTOR_V2_SHORT_DRIFT_MIN="${STEP5_FACTOR_V2_SHORT_DRIFT_MIN:--1.20}"
STEP5_FACTOR_V2_SHORT_DRIFT_MAX="${STEP5_FACTOR_V2_SHORT_DRIFT_MAX:--0.30}"
STEP5_FACTOR_V2_SHORT_BIAS_MIN="${STEP5_FACTOR_V2_SHORT_BIAS_MIN:--0.40}"
STEP5_FACTOR_V2_SHORT_BIAS_MAX="${STEP5_FACTOR_V2_SHORT_BIAS_MAX:--0.10}"
STEP5_FACTOR_V2_SHORT_RET20_MIN="${STEP5_FACTOR_V2_SHORT_RET20_MIN:--0.25}"
STEP5_FACTOR_V2_SHORT_RET20_MAX="${STEP5_FACTOR_V2_SHORT_RET20_MAX:--0.01}"
STEP5_FACTOR_V2_ATR_HARD_MAX_PCT="${STEP5_FACTOR_V2_ATR_HARD_MAX_PCT:-0.07}"
STEP5_FACTOR_V2_RANGE_HARD_MAX_PCT="${STEP5_FACTOR_V2_RANGE_HARD_MAX_PCT:-0.14}"
STEP114_CONFIG_FILE="${STEP114_CONFIG_FILE:-$ROOT_DIR/config/step114_strategy_v1.json}"
STEP7_CORE_LIVE_ROOT="${STEP7_CORE_LIVE_ROOT:-$ROOT_DIR/data/live/step7_core}"
STEP7_WRITE_TRADE_SHEET="${STEP7_WRITE_TRADE_SHEET:-1}"      # 1=write trade sheet (pre-slippage visibility)
STEP7_NIGHTLY_DISABLE_SLIPPAGE_CAP="${STEP7_NIGHTLY_DISABLE_SLIPPAGE_CAP:-1}"  # 1=nightly core Step7 ignores slippage gate
STEP7_NIGHTLY_DISABLE_VWAP_GATE="${STEP7_NIGHTLY_DISABLE_VWAP_GATE:-1}"         # 1=nightly core Step7 ignores vwap_unpinned gate
STEP5B_CACHE_DIR="${STEP5B_CACHE_DIR:-$ROOT_DIR/data/cache/metadata/av_overview}"
STEP5B_MAX_CACHE_AGE_DAYS="${STEP5B_MAX_CACHE_AGE_DAYS:-7}"
STEP5B_ENABLE_YAHOO_FALLBACK="${STEP5B_ENABLE_YAHOO_FALLBACK:-0}"
STEP5B_PAUSE_SEC="${STEP5B_PAUSE_SEC:-0.0}"
STEP_TIMINGS_LOG="${STEP_TIMINGS_LOG:-$ROOT_DIR/logs/step_timings.log}"
RUN_ARCHIVE_STRICT="${RUN_ARCHIVE_STRICT:-0}"   # 1=archive conversion failure aborts run, 0=warn and continue core
SHARED_OHLCV_DIR="${SHARED_OHLCV_DIR:-$ROOT_DIR/data/cache/ohlcv/shared}"
SHARED_OHLCV_SOURCE_ORDER="${SHARED_OHLCV_SOURCE_ORDER:-cache,db,vendor}"
SHARED_OHLCV_WINDOW_DAYS="${SHARED_OHLCV_WINDOW_DAYS:-425}"  # max(260+10, 260+10, max(365,200)+60)

if [ "$STEP5_V6_PRIORITY_FREQUENCY" != "weekly" ] && [ "$STEP5_V6_PRIORITY_FREQUENCY" != "always" ]; then
  echo "[run_all] WARN: invalid STEP5_V6_PRIORITY_FREQUENCY=$STEP5_V6_PRIORITY_FREQUENCY (expected weekly|always); defaulting to always"
  STEP5_V6_PRIORITY_FREQUENCY="always"
fi

# Ensure basic structure
mkdir -p "$CORE_OUT_DIR" "$TAPE_DIR" "$(dirname "$STEP_TIMINGS_LOG")" "$SHARED_OHLCV_DIR"

fail_run() {
  echo "[run_all] ERROR: $*" >&2
  exit 1
}

log_step_timing() {
  local step="$1"
  local duration_sec="$2"
  local rc="$3"
  printf '%s\trun_id=%s_%s\tblock=core\tstep=%s\tduration_sec=%s\trc=%s\n' \
    "$(date '+%Y-%m-%d %H:%M:%S')" \
    "$RUN_DATE" \
    "$RUN_HHMM" \
    "$step" \
    "$duration_sec" \
    "$rc" >> "$STEP_TIMINGS_LOG"
}

run_and_log_step() {
  local step="$1"
  shift
  local start_ts end_ts rc duration_sec
  start_ts="$(date +%s)"
  set +e
  "$@"
  rc=$?
  set -e
  end_ts="$(date +%s)"
  duration_sec=$((end_ts - start_ts))
  log_step_timing "$step" "$duration_sec" "$rc"
  return "$rc"
}

wait_for_jobs() {
  local rc=0
  local pid
  for pid in "$@"; do
    if ! wait "$pid"; then
      rc=1
    fi
  done
  return "$rc"
}

shift_iso_date() {
  "$PY" - "$1" "$2" <<'PY'
import sys
import pandas as pd
base = pd.to_datetime(sys.argv[1]).normalize()
delta_days = int(sys.argv[2])
print((base - pd.Timedelta(days=delta_days)).date().isoformat())
PY
}

require_file() {
  local path="$1"
  local label="$2"
  [ -f "$path" ] || fail_run "$label not found: $path"
}

latest_file() {
  local dir="$1"
  local pattern="$2"
  ls -1t "$dir"/$pattern 2>/dev/null | head -n 1 || true
}

record_tape() {
  local step="$1"
  local csv_path="${2:-}"
  local asof_date="${3:-$RUN_DATE}"
  if [ -z "$csv_path" ] || [ ! -f "$csv_path" ]; then
    return 0
  fi
  if [ ! -f "$TAPE_RECORDER" ]; then
    echo "[run_all] WARN: tape recorder missing: $TAPE_RECORDER"
    return 0
  fi
  "$PY" "$TAPE_RECORDER" \
    --step "$step" \
    --csv "$csv_path" \
    --tape-root "$TAPE_DIR" \
    --asof-date "$asof_date" >/dev/null 2>&1 || echo "[run_all] WARN: tape record failed for $step"
}

run_step5_v6_gate() {
  local input_csv="$1"
  local step1_csv="${2:-}"
  local step01_hist="${3:-}"
  local output_csv="$4"
  local step_timing_tag="${5:-core_step05_v6_gate}"

  if [ "$RUN_STEP5_V6_GATE" != "1" ]; then
    echo "$input_csv"
    return 0
  fi
  if [ -z "$input_csv" ] || [ ! -f "$input_csv" ]; then
    echo "$input_csv"
    return 0
  fi

  local gate_cmd=(
    "$PY" "$ROOT_DIR/scripts/step5_v6e_system10_gate.py"
    --input "$input_csv"
    --output-combined "$output_csv"
  )
  if [ -n "$step1_csv" ] && [ -f "$step1_csv" ]; then
    gate_cmd+=(--step1-csv "$step1_csv")
  fi
  if [ -n "$step01_hist" ] && [ -f "$step01_hist" ]; then
    gate_cmd+=(--step01-history "$step01_hist")
  fi
  if [ -n "${STEP4_LATEST:-}" ] && [ -f "$STEP4_LATEST" ]; then
    gate_cmd+=(--regime-csv "$STEP4_LATEST")
  fi
  if [ "$STEP5_V6_NO_SHORT_CONVERT" = "1" ]; then
    gate_cmd+=(--no-short-convert)
  fi
  if [ -n "${STEP5_V6_SHORT_SUITE:-}" ]; then
    gate_cmd+=(--short-suite "$STEP5_V6_SHORT_SUITE")
  fi
  if [ "$RUN_STEP5_V6_DYNAMIC_PRIORITY" = "1" ] && [ -n "${STEP5_V6_PRIORITY_JSON:-}" ]; then
    gate_cmd+=(--priority-override-json "$STEP5_V6_PRIORITY_JSON")
  fi
  gate_cmd+=(--no-aux-outputs)
  gate_cmd+=(--prod-minimal)

  run_and_log_step "$step_timing_tag" "${gate_cmd[@]}" >&2 || fail_run "Step5 V6 gate failed for $input_csv"
  echo "$output_csv"
}

update_v6_dynamic_priorities() {
  if [ "$RUN_STEP5_V6_DYNAMIC_PRIORITY" != "1" ]; then
    return 0
  fi
  local upd_script="$ROOT_DIR/scripts/tools/update_v6_dynamic_priorities.py"
  local exits_csv="$STEP7_CORE_LIVE_ROOT/ledger/exits.csv"
  if [ ! -f "$upd_script" ]; then
    echo "[run_all] WARN: dynamic priority updater missing: $upd_script"
    return 0
  fi
  if ! run_and_log_step core_step05_v6_dynamic_priority "$PY" "$upd_script" \
    --exits-csv "$exits_csv" \
    --out-json "$STEP5_V6_PRIORITY_JSON" \
    --asof-date "$RUN_DATE" \
    --lookback-days "$STEP5_V6_PRIORITY_LOOKBACK_DAYS" \
    --half-life-days "$STEP5_V6_PRIORITY_HALFLIFE_DAYS" \
    --gamma "$STEP5_V6_PRIORITY_GAMMA" \
    --k "$STEP5_V6_PRIORITY_K" \
    --max-rank-shift "$STEP5_V6_PRIORITY_MAX_SHIFT" \
    --min-n-eff "$STEP5_V6_PRIORITY_MIN_NEFF" \
    --frequency "$STEP5_V6_PRIORITY_FREQUENCY"; then
    echo "[run_all] WARN: dynamic v6 priority update failed; continuing with static priorities."
  fi
}

prune_core_outputs_minimal() {
  # Keep a compact production-facing set under data/outputs/core:
  # - latest Step4 regime file (intraday uses it)
  # - latest Step5 entry + signals + V6 outputs for T1/T2
  # - today's Step7 orders for T1/T2
  # Everything else is transient/intermediate and already persisted to tape.
  local keep=()
  local f=""
  f="$(latest_file "$CORE_OUT_DIR" "step4_market_regime_*.csv")"
  [ -n "$f" ] && keep+=("$f")
  f="$(latest_file "$CORE_OUT_DIR" "step5_entry_*_T1.csv")"
  [ -n "$f" ] && keep+=("$f")
  f="$(latest_file "$CORE_OUT_DIR" "step5_entry_*_T2.csv")"
  [ -n "$f" ] && keep+=("$f")
  f="$(latest_file "$CORE_OUT_DIR" "step5_signals_*_T1.csv")"
  [ -n "$f" ] && keep+=("$f")
  f="$(latest_file "$CORE_OUT_DIR" "step5_signals_*_T2.csv")"
  [ -n "$f" ] && keep+=("$f")
  f="$(latest_file "$CORE_OUT_DIR" "step5_entry_*_T1_v6e.csv")"
  [ -n "$f" ] && keep+=("$f")
  f="$(latest_file "$CORE_OUT_DIR" "step5_entry_*_T2_v6e.csv")"
  [ -n "$f" ] && keep+=("$f")
  f="$(latest_file "$CORE_OUT_DIR" "step7_orders_${RUN_DATE}_T1.csv")"
  [ -n "$f" ] && keep+=("$f")
  f="$(latest_file "$CORE_OUT_DIR" "step7_orders_${RUN_DATE}_T2.csv")"
  [ -n "$f" ] && keep+=("$f")
  if [ "$STEP7_WRITE_TRADE_SHEET" = "1" ]; then
    f="$(latest_file "$CORE_OUT_DIR" "step7_trade_sheet_${RUN_DATE}_T1.csv")"
    [ -n "$f" ] && keep+=("$f")
    f="$(latest_file "$CORE_OUT_DIR" "step7_trade_sheet_${RUN_DATE}_T2.csv")"
    [ -n "$f" ] && keep+=("$f")
  fi

  if [ "${#keep[@]}" -eq 0 ]; then
    return 0
  fi

  while IFS= read -r path; do
    local keep_it=0
    for k in "${keep[@]}"; do
      if [ "$path" = "$k" ]; then
        keep_it=1
        break
      fi
    done
    if [ "$keep_it" -eq 0 ]; then
      rm -f "$path"
    fi
  done < <(find "$CORE_OUT_DIR" -maxdepth 1 -type f)
}

finalize_archive() {
  if [ ! -d "${ARCHIVE_DIR:-}" ]; then
    echo "[run_all] ERROR: Archive directory missing: ${ARCHIVE_DIR:-<unset>}" >&2
    exit 1
  fi
  if [ ! -x "$PY" ]; then
    echo "[run_all] ERROR: Python not executable: $PY" >&2
    exit 1
  fi
  CONVERTER="$ROOT_DIR/../utilities/csv_to_parquet_converter.py"
  if [ ! -f "$CONVERTER" ]; then
    echo "[run_all] ERROR: Converter not found: $CONVERTER" >&2
    exit 1
  fi

  # No-op when there are no CSVs in archive snapshot (common on first run / already-parquet state).
  if [ -z "$(find "$ARCHIVE_DIR" -type f -name "*.csv" -print -quit)" ]; then
    echo "[run_all] No CSV files found in archive snapshot. Skipping conversion."
    return 0
  fi

  local attempt=1
  local max_attempts=3
  local rc=0
  while [ "$attempt" -le "$max_attempts" ]; do
    echo "[run_all] Converting CSV to Parquet (attempt ${attempt}/${max_attempts})..."
    set +e
    "$PY" "$CONVERTER" "$ARCHIVE_DIR" --recursive --delete-csv
    rc=$?
    set -e
    if [ "$rc" -eq 0 ]; then
      break
    fi
    attempt=$((attempt + 1))
  done

  if [ "$rc" -ne 0 ]; then
    if [ "$RUN_ARCHIVE_STRICT" = "1" ]; then
      echo "[run_all] ERROR: Parquet conversion failed after ${max_attempts} attempts. Leaving CSV files in place." >&2
      exit "$rc"
    fi
    echo "[run_all] WARN: Parquet conversion failed after ${max_attempts} attempts. Continuing core run with CSV files in archive." >&2
  fi
}

resolve_step97_hhmm_from_db() {
  local session_date="$1"
  local target_hhmm="${2:-auto}"
  "$PY" - "$session_date" "$target_hhmm" <<'PY'
import sys
import re
import os

try:
    import psycopg2
except Exception:
    print("")
    raise SystemExit(0)

session_date = str(sys.argv[1]).strip()
target_hhmm = str(sys.argv[2] if len(sys.argv) > 2 else "auto").strip().lower()

def _norm_hhmm(v: str) -> str:
    txt = re.sub(r"[^0-9]", "", str(v or ""))
    if len(txt) == 4:
        return txt
    return ""

cutoff = _norm_hhmm(target_hhmm) if target_hhmm not in {"", "auto"} else ""

host = str(os.getenv("PGHOST", "")).strip()
port = str(os.getenv("PGPORT", "5432")).strip()
db = str(os.getenv("PGDATABASE", "")).strip()
user = str(os.getenv("PGUSER", "")).strip()
pw = str(os.getenv("PGPASSWORD", "")).strip()
if not host or not db or not user:
    print("")
    raise SystemExit(0)

try:
    con = psycopg2.connect(
        host=host,
        port=int(port),
        dbname=db,
        user=user,
        password=pw,
    )
except Exception:
    print("")
    raise SystemExit(0)

with con:
    with con.cursor() as cur:
        if cutoff:
            cur.execute(
                """
                SELECT TO_CHAR(snapshot_ts, 'HH24MI') AS hhmm
                FROM av_options_chain_snapshot
                WHERE asof_date = %s
                  AND TO_CHAR(snapshot_ts, 'HH24MI') <= %s
                ORDER BY snapshot_ts DESC
                LIMIT 1
                """,
                [session_date, cutoff],
            )
        else:
            cur.execute(
                """
                SELECT TO_CHAR(snapshot_ts, 'HH24MI') AS hhmm
                FROM av_options_chain_snapshot
                WHERE asof_date = %s
                ORDER BY snapshot_ts DESC
                LIMIT 1
                """,
                [session_date],
            )
        row = cur.fetchone()
con.close()

print(str(row[0]).zfill(4) if row and row[0] else "")
PY
}

# --- CORE BLOCK (Evening Run) ---
if [ "$RUN_CORE_BLOCK" = "1" ]; then
    echo "[run_all] Starting Core Evening Run..."
    CORE_START_TS="$(date +%s)"
    # Optional: archive current outputs BEFORE clearing/overwriting
    if [ "$RUN_ARCHIVE" = "1" ]; then
      ARCHIVE_DIR="$ROOT_DIR/data/archive/runs/${RUN_DATE}"
      mkdir -p "$ARCHIVE_DIR/core" "$ARCHIVE_DIR/sniper"
      if [ -d "$ROOT_DIR/data/outputs/core" ]; then
        cp -a "$ROOT_DIR/data/outputs/core/." "$ARCHIVE_DIR/core/"
      fi
      if [ -d "$ROOT_DIR/data/outputs/sniper" ]; then
        cp -a "$ROOT_DIR/data/outputs/sniper/." "$ARCHIVE_DIR/sniper/"
      fi
      finalize_archive
      echo "[run_all] Archive complete: $ARCHIVE_DIR"
    fi

    # Clear core and sniper directories for the NEW day
    rm -rf "$CORE_OUT_DIR"/*
    rm -rf "$OUTPUTS_DIR/sniper"/*

    # Step 0 ATS file download/sync removed from core path.
    # ATS is now ingested by market_data orchestrator at 21:00 into Postgres.
    echo "[run_all] ATS sync is external (21:00 job). Step1 will read ATS from Postgres."

    STEP1_PIDS=()
    run_and_log_step core_step01_t1 "$PY" "$ROOT_DIR/scripts/step1_ats_anomaly.py" \
      --ats-dir "$ATS_DIR" \
      --out-dir "$CORE_OUT_DIR" \
      --tier-mode T1 \
      --exclude-etf \
      --exclude-name-keywords "ETF,ETN,TRUST,FUND,WARRANT,RIGHT,UNIT,DEPOSITARY" \
      --lookback 12 \
      --min-history 8 \
      --input-weeks 26 \
      --z-threshold 2.0 \
      --percentile-threshold 0.90 \
      --min-venues 4 \
      --min-weekly-shares 250000 \
      --std-floor-abs 1000 \
      --std-floor-frac 0.15 \
      --venue-alpha 0.35 \
      --pct-anomaly-min-z -999.0 \
      --min-insti-score 0.0 \
      --quiet-pct-threshold 0.583 \
      --quiet-pct-strict-threshold 0.417 \
      --verbose &
    STEP1_PIDS+=($!)
    run_and_log_step core_step01_t2 "$PY" "$ROOT_DIR/scripts/step1_ats_anomaly.py" \
      --ats-dir "$ATS_DIR" \
      --out-dir "$CORE_OUT_DIR" \
      --tier-mode T2 \
      --exclude-etf \
      --exclude-name-keywords "ETF,ETN,TRUST,FUND,WARRANT,RIGHT,UNIT,DEPOSITARY" \
      --lookback 12 \
      --min-history 8 \
      --input-weeks 26 \
      --z-threshold 2.0 \
      --percentile-threshold 0.90 \
      --min-venues 4 \
      --min-weekly-shares 150000 \
      --std-floor-abs 2000 \
      --std-floor-frac 0.20 \
      --venue-alpha 0.35 \
      --pct-anomaly-min-z -999.0 \
      --min-insti-score 0.0 \
      --quiet-pct-threshold 0.583 \
      --quiet-pct-strict-threshold 0.417 \
      --verbose &
    STEP1_PIDS+=($!)
    wait_for_jobs "${STEP1_PIDS[@]}" || fail_run "Step1 ATS anomaly failed"
    STEP1_T1="$(latest_file "$CORE_OUT_DIR" "step1_candidates_*_T1.csv")"
    record_tape "step01_candidates_T1" "$STEP1_T1" "$RUN_DATE"
    record_tape "step01_history_T1" "$CORE_OUT_DIR/step1_weekly_agg_history_T1.csv" "$RUN_DATE"
    STEP1_T2="$(latest_file "$CORE_OUT_DIR" "step1_candidates_*_T2.csv")"
    record_tape "step01_candidates_T2" "$STEP1_T2" "$RUN_DATE"
    record_tape "step01_history_T2" "$CORE_OUT_DIR/step1_weekly_agg_history_T2.csv" "$RUN_DATE"
    SHARED_OHLCV_PATH=""
    SHARED_OHLCV_STEP_ARGS=()
    SHARED_OHLCV_START_DATE="$(shift_iso_date "$RUN_DATE" "$SHARED_OHLCV_WINDOW_DAYS")"
    SHARED_OHLCV_PATH="$SHARED_OHLCV_DIR/core_ohlcv_snapshot_${RUN_DATE}_${RUN_HHMM}.parquet"
    SHARED_OHLCV_INPUTS=0
    SHARED_OHLCV_CMD=(
      "$PY" "$ROOT_DIR/scripts/tools/build_shared_ohlcv_snapshot.py"
      --out-parquet "$SHARED_OHLCV_PATH"
      --start-date "$SHARED_OHLCV_START_DATE"
      --end-date "$RUN_DATE"
      --provider-preference alphavantage
      --source-order "$SHARED_OHLCV_SOURCE_ORDER"
      --verbose
    )
    if [ -f "${STEP1_T1:-}" ]; then
      SHARED_OHLCV_CMD+=(--ticker-csv "$STEP1_T1")
      SHARED_OHLCV_INPUTS=1
    fi
    if [ -f "${STEP1_T2:-}" ]; then
      SHARED_OHLCV_CMD+=(--ticker-csv "$STEP1_T2")
      SHARED_OHLCV_INPUTS=1
    fi
    if [ "$SHARED_OHLCV_INPUTS" != "1" ]; then
      fail_run "No Step1 ticker CSVs found for shared OHLCV snapshot build."
    fi
    run_and_log_step core_shared_ohlcv_snapshot "${SHARED_OHLCV_CMD[@]}" || fail_run "Shared OHLCV snapshot build failed"
    require_file "$SHARED_OHLCV_PATH" "shared_ohlcv_snapshot"
    SHARED_OHLCV_STEP_ARGS=(--ohlcv-snapshot-parquet "$SHARED_OHLCV_PATH")

    # Step 2: Liquidity
    STEP2_PIDS=()
    if [ -f "${STEP1_T1:-}" ]; then
      run_and_log_step core_step02_t1 "$PY" "$ROOT_DIR/scripts/step2_liquidity_vol.py" \
        --in-csv "$STEP1_T1" \
        --out-dir "$CORE_OUT_DIR" \
        --source alphavantage \
        --lookback-days 260 \
        --cache-dir "$ROOT_DIR/data/cache/ohlcv" \
        --max-cache-age-days 1 \
        --refresh-buffer-bdays 3 \
        --pause-sec 0.1 \
        --workers "${QM_WORKERS_STEP2}" \
        --min-adv-usd 3000000 \
        --min-atr-pct 0.012 \
        --max-atr-pct 0.08 \
        --min-vol-persist 0.50 \
        --min-capability 0.25 \
        "${SHARED_OHLCV_STEP_ARGS[@]}" \
        --verbose &
      STEP2_PIDS+=($!)
    fi
    if [ -f "${STEP1_T2:-}" ]; then
      run_and_log_step core_step02_t2 "$PY" "$ROOT_DIR/scripts/step2_liquidity_vol.py" \
        --in-csv "$STEP1_T2" \
        --out-dir "$CORE_OUT_DIR" \
        --source alphavantage \
        --lookback-days 260 \
        --cache-dir "$ROOT_DIR/data/cache/ohlcv" \
        --max-cache-age-days 1 \
        --refresh-buffer-bdays 3 \
        --pause-sec 0.1 \
        --workers "${QM_WORKERS_STEP2}" \
        --min-adv-usd 1500000 \
        --min-atr-pct 0.015 \
        --max-atr-pct 0.085 \
        --min-vol-persist 0.55 \
        --min-capability 0.25 \
        "${SHARED_OHLCV_STEP_ARGS[@]}" \
        --verbose &
      STEP2_PIDS+=($!)
    fi
    if [ "${#STEP2_PIDS[@]}" -gt 0 ]; then
      wait_for_jobs "${STEP2_PIDS[@]}" || fail_run "Step2 liquidity failed"
    fi
    STEP2_T1_LATEST="$(latest_file "$CORE_OUT_DIR" "step2_tradable_*_T1.csv")"
    record_tape "step02_T1" "$STEP2_T1_LATEST" "$RUN_DATE"
    STEP2_T2_LATEST="$(latest_file "$CORE_OUT_DIR" "step2_tradable_*_T2.csv")"
    record_tape "step02_T2" "$STEP2_T2_LATEST" "$RUN_DATE"

    # Step 3: VWAP
    STEP2_T1="$(latest_file "$CORE_OUT_DIR" "step2_tradable_*_T1.csv")"
    STEP2_T2="$(latest_file "$CORE_OUT_DIR" "step2_tradable_*_T2.csv")"
    STEP3_PIDS=()
    if [ -n "$STEP2_T1" ]; then
      run_and_log_step core_step03_t1 "$PY" "$ROOT_DIR/scripts/step3_vwap_behavior.py" \
        --in-csv "$STEP2_T1" \
        --out-dir "$CORE_OUT_DIR" \
        --source alphavantage \
        --lookback-days 260 \
        --cache-dir "$ROOT_DIR/data/cache/ohlcv" \
        --cache-fresh-days 1 \
        --refresh-buffer-bdays 3 \
        --rank-mode lanes \
        --min-travel-60d 0.18 \
        --min-vol-persist 0.40 \
        --pause-sec 0.1 \
        --workers "${QM_WORKERS_STEP3}" \
        --anchor latest \
        --show-top 25 \
        "${SHARED_OHLCV_STEP_ARGS[@]}" \
        --verbose &
      STEP3_PIDS+=($!)
    fi
    if [ -n "$STEP2_T2" ]; then
      run_and_log_step core_step03_t2 "$PY" "$ROOT_DIR/scripts/step3_vwap_behavior.py" \
        --in-csv "$STEP2_T2" \
        --out-dir "$CORE_OUT_DIR" \
        --source alphavantage \
        --lookback-days 260 \
        --cache-dir "$ROOT_DIR/data/cache/ohlcv" \
        --cache-fresh-days 1 \
        --refresh-buffer-bdays 3 \
        --rank-mode lanes \
        --min-travel-60d 0.16 \
        --min-vol-persist 0.35 \
        --pause-sec 0.1 \
        --workers "${QM_WORKERS_STEP3}" \
        --anchor latest \
        --show-top 25 \
        "${SHARED_OHLCV_STEP_ARGS[@]}" \
        --verbose &
      STEP3_PIDS+=($!)
    fi
    if [ "${#STEP3_PIDS[@]}" -gt 0 ]; then
      wait_for_jobs "${STEP3_PIDS[@]}" || fail_run "Step3 VWAP failed"
    fi
    STEP3_T1_LATEST="$(latest_file "$CORE_OUT_DIR" "step3_ranked_step2_tradable_*_T1.csv")"
    record_tape "step03_T1" "$STEP3_T1_LATEST" "$RUN_DATE"
    STEP3_T2_LATEST="$(latest_file "$CORE_OUT_DIR" "step3_ranked_step2_tradable_*_T2.csv")"
    record_tape "step03_T2" "$STEP3_T2_LATEST" "$RUN_DATE"

    # Step 4: Regime
    run_and_log_step core_step04 "$PY" "$ROOT_DIR/scripts/step4_market_regime.py" \
      --out-dir "$CORE_OUT_DIR" \
      --source alphavantage \
      --source-order "$SHARED_OHLCV_SOURCE_ORDER" \
      --cache-dir "$ROOT_DIR/data/raw/market_raw" \
      --cache-fresh-bdays 0 \
      --verbose
    STEP4_LATEST="$(latest_file "$CORE_OUT_DIR" "step4_market_regime_*.csv")"
    record_tape "step04" "$STEP4_LATEST" "$RUN_DATE"

    # Earnings calendar sync (single AV call; used by Step5/Step7 earnings proximity rules).
    if [ "$RUN_EARNINGS_CALENDAR_SYNC" = "1" ]; then
      if [ -f "$EARNINGS_SYNC_SCRIPT" ]; then
        if ! run_and_log_step core_pre_earnings_calendar "$PY" "$EARNINGS_SYNC_SCRIPT" \
          --horizon "$EARNINGS_CALENDAR_HORIZON" \
          --asof-date "$RUN_DATE" \
          --stale-days "$EARNINGS_STALE_DAYS"; then
          echo "[run_all] WARN: earnings calendar sync failed; continuing with existing DB rows."
        fi
      else
        echo "[run_all] WARN: earnings sync script missing: $EARNINGS_SYNC_SCRIPT"
      fi
    fi

    # Step 5: Entry
    STEP3_T1="$(latest_file "$CORE_OUT_DIR" "step3_ranked_step2_tradable_*_T1.csv")"
    STEP3_T2="$(latest_file "$CORE_OUT_DIR" "step3_ranked_step2_tradable_*_T2.csv")"
    STEP5_RAN=0
    STEP5_T1_LATEST=""
    STEP5_T2_LATEST=""
    STEP5_V6_T1=""
    STEP5_V6_T2=""
    STEP5_SIGNAL_SIDE_ARG=""
    if [ "$RUN_STEP5_SIGNALS_SIDECAR" != "1" ]; then
      STEP5_SIGNAL_SIDE_ARG="--no-signals-output"
    fi
    STEP5_PIDS=()
    if [ -n "$STEP3_T1" ]; then
      run_and_log_step core_step05_t1 "$PY" "$ROOT_DIR/scripts/step5_entry_trigger.py" \
        --in-csv "$STEP3_T1" \
        --step1-csv "$STEP1_T1" \
        --step4-csv "$STEP4_LATEST" \
        --out-dir "$CORE_OUT_DIR" \
        --source alphavantage \
        --scan-days 1 \
        --lookback-days 365 \
        --cons-bars 10 \
        --buffer-pct 0.001 \
        --buffer-atr-mult 0.5 \
        --buffer-cap-pct 0.02 \
        --breakout-range-max-pct 0.18 \
        --accept-closes 2 \
        --vol-ma 20 \
        --vol-mult 1.20 \
        --vwap-pin-pct 0.003 \
        --range-max-pct 0.12 \
        --edge-pct 0.02 \
        --vol-build-mult 1.05 \
        --latent-vwap-min 0.01 \
        --latent-compression-min 20 \
        --latent-volpersist-min 0.60 \
        --latent-absorption-min 0 \
        --latent-trigger-bps 25 \
        --direction-model "$STEP5_DIRECTION_MODEL" \
        --factor-bias-avwap-min 0.03 \
        --factor-ret20-min 0.02 \
        --factor-volpersist-min 0.35 \
        --factor-range-hard-max-pct 0.25 \
        --factor-v2-long-drift-min "$STEP5_FACTOR_V2_LONG_DRIFT_MIN" \
        --factor-v2-long-drift-max "$STEP5_FACTOR_V2_LONG_DRIFT_MAX" \
        --factor-v2-long-bias-min "$STEP5_FACTOR_V2_LONG_BIAS_MIN" \
        --factor-v2-long-bias-max "$STEP5_FACTOR_V2_LONG_BIAS_MAX" \
        --factor-v2-long-ret20-min "$STEP5_FACTOR_V2_LONG_RET20_MIN" \
        --factor-v2-long-ret20-max "$STEP5_FACTOR_V2_LONG_RET20_MAX" \
        --factor-v2-short-drift-min "$STEP5_FACTOR_V2_SHORT_DRIFT_MIN" \
        --factor-v2-short-drift-max "$STEP5_FACTOR_V2_SHORT_DRIFT_MAX" \
        --factor-v2-short-bias-min "$STEP5_FACTOR_V2_SHORT_BIAS_MIN" \
        --factor-v2-short-bias-max "$STEP5_FACTOR_V2_SHORT_BIAS_MAX" \
        --factor-v2-short-ret20-min "$STEP5_FACTOR_V2_SHORT_RET20_MIN" \
        --factor-v2-short-ret20-max "$STEP5_FACTOR_V2_SHORT_RET20_MAX" \
        --factor-v2-atr-hard-max-pct "$STEP5_FACTOR_V2_ATR_HARD_MAX_PCT" \
        --factor-v2-range-hard-max-pct "$STEP5_FACTOR_V2_RANGE_HARD_MAX_PCT" \
        --max-anomaly-age-bdays 25 \
        --anomaly-anchor-pre-bdays 5 \
        --anomaly-anchor-post-bdays 25 \
        --cache-dir "$ROOT_DIR/data/cache/ohlcv" \
        --pause-sec 0.0 \
        --workers "${QM_WORKERS_STEP5}" \
        "${SHARED_OHLCV_STEP_ARGS[@]}" \
        ${STEP5_SIGNAL_SIDE_ARG:+$STEP5_SIGNAL_SIDE_ARG} \
        --skip-5b \
        --show-top 50 \
        --verbose &
      STEP5_PIDS+=($!)
    fi
    if [ -n "$STEP3_T2" ]; then
      run_and_log_step core_step05_t2 "$PY" "$ROOT_DIR/scripts/step5_entry_trigger.py" \
        --in-csv "$STEP3_T2" \
        --step1-csv "$STEP1_T2" \
        --step4-csv "$STEP4_LATEST" \
        --out-dir "$CORE_OUT_DIR" \
        --source alphavantage \
        --scan-days 1 \
        --lookback-days 365 \
        --cons-bars 10 \
        --buffer-pct 0.001 \
        --buffer-atr-mult 0.5 \
        --buffer-cap-pct 0.02 \
        --breakout-range-max-pct 0.18 \
        --accept-closes 2 \
        --vol-ma 20 \
        --vol-mult 1.30 \
        --vwap-pin-pct 0.0035 \
        --range-max-pct 0.12 \
        --edge-pct 0.02 \
        --vol-build-mult 1.05 \
        --latent-vwap-min 0.01 \
        --latent-compression-min 24 \
        --latent-volpersist-min 0.65 \
        --latent-absorption-min 0 \
        --latent-trigger-bps 30 \
        --direction-model "$STEP5_DIRECTION_MODEL" \
        --factor-bias-avwap-min 0.03 \
        --factor-ret20-min 0.02 \
        --factor-volpersist-min 0.35 \
        --factor-range-hard-max-pct 0.25 \
        --factor-v2-long-drift-min "$STEP5_FACTOR_V2_LONG_DRIFT_MIN" \
        --factor-v2-long-drift-max "$STEP5_FACTOR_V2_LONG_DRIFT_MAX" \
        --factor-v2-long-bias-min "$STEP5_FACTOR_V2_LONG_BIAS_MIN" \
        --factor-v2-long-bias-max "$STEP5_FACTOR_V2_LONG_BIAS_MAX" \
        --factor-v2-long-ret20-min "$STEP5_FACTOR_V2_LONG_RET20_MIN" \
        --factor-v2-long-ret20-max "$STEP5_FACTOR_V2_LONG_RET20_MAX" \
        --factor-v2-short-drift-min "$STEP5_FACTOR_V2_SHORT_DRIFT_MIN" \
        --factor-v2-short-drift-max "$STEP5_FACTOR_V2_SHORT_DRIFT_MAX" \
        --factor-v2-short-bias-min "$STEP5_FACTOR_V2_SHORT_BIAS_MIN" \
        --factor-v2-short-bias-max "$STEP5_FACTOR_V2_SHORT_BIAS_MAX" \
        --factor-v2-short-ret20-min "$STEP5_FACTOR_V2_SHORT_RET20_MIN" \
        --factor-v2-short-ret20-max "$STEP5_FACTOR_V2_SHORT_RET20_MAX" \
        --factor-v2-atr-hard-max-pct "$STEP5_FACTOR_V2_ATR_HARD_MAX_PCT" \
        --factor-v2-range-hard-max-pct "$STEP5_FACTOR_V2_RANGE_HARD_MAX_PCT" \
        --max-anomaly-age-bdays 20 \
        --anomaly-anchor-pre-bdays 5 \
        --anomaly-anchor-post-bdays 20 \
        --cache-dir "$ROOT_DIR/data/cache/ohlcv" \
        --pause-sec 0.0 \
        --workers "${QM_WORKERS_STEP5}" \
        "${SHARED_OHLCV_STEP_ARGS[@]}" \
        ${STEP5_SIGNAL_SIDE_ARG:+$STEP5_SIGNAL_SIDE_ARG} \
        --skip-5b \
        --show-top 50 \
        --verbose &
      STEP5_PIDS+=($!)
    fi
    if [ "${#STEP5_PIDS[@]}" -gt 0 ]; then
      wait_for_jobs "${STEP5_PIDS[@]}" || fail_run "Step5 entry trigger failed"
      STEP5_RAN=1
    fi
    update_v6_dynamic_priorities
    STEP5_T1_LATEST="$(latest_file "$CORE_OUT_DIR" "step5_entry_*_T1.csv")"
    record_tape "step05_T1" "$STEP5_T1_LATEST" "$RUN_DATE"
    if [ -n "$STEP5_T1_LATEST" ] && [ -f "$STEP5_T1_LATEST" ]; then
      STEP5_V6_T1="$(run_step5_v6_gate "$STEP5_T1_LATEST" "$STEP1_T1" "$TAPE_DIR/step01_history.parquet" "${STEP5_T1_LATEST%.csv}_v6e.csv" "core_step05_v6_gate_t1")"
      record_tape "step05_v6_T1" "$STEP5_V6_T1" "$RUN_DATE"
    fi
    STEP5_T2_LATEST="$(latest_file "$CORE_OUT_DIR" "step5_entry_*_T2.csv")"
    record_tape "step05_T2" "$STEP5_T2_LATEST" "$RUN_DATE"
    if [ -n "$STEP5_T2_LATEST" ] && [ -f "$STEP5_T2_LATEST" ]; then
      STEP5_V6_T2="$(run_step5_v6_gate "$STEP5_T2_LATEST" "$STEP1_T2" "$TAPE_DIR/step01_history.parquet" "${STEP5_T2_LATEST%.csv}_v6e.csv" "core_step05_v6_gate_t2")"
      record_tape "step05_v6_T2" "$STEP5_V6_T2" "$RUN_DATE"
    fi

    # Step 5b: Enrichment (single orchestrator-managed run).
    # Keep --skip-5b on Step5 calls above to prevent duplicate Step5b executions.
    if [ "$RUN_STEP5B" = "1" ]; then
      if [ "$STEP5_RAN" = "1" ]; then
        if [ -f "$STEP5_UNIVERSE_LOG_PATH" ]; then
          run_and_log_step core_step05b_enrich env \
            QM_STEP5B_ENABLE_YAHOO_FALLBACK="$STEP5B_ENABLE_YAHOO_FALLBACK" \
            "$PY" "$ROOT_DIR/scripts/step5b_enrich_universe.py" \
            --in-parquet "$STEP5_UNIVERSE_LOG_PATH" \
            --out-parquet "$STEP5B_HISTORY_PATH" \
            --asof-date "$RUN_DATE" \
            --cache-dir "$STEP5B_CACHE_DIR" \
            --max-cache-age-days "$STEP5B_MAX_CACHE_AGE_DAYS" \
            --pause-sec "$STEP5B_PAUSE_SEC" \
            --workers "${QM_WORKERS_API}" \
            --verbose || echo "[run_all] WARN: Step5b enrichment failed; continuing to Step7/email."
        else
          echo "[run_all] WARN: Step5b skipped; missing Step5 universe log: $STEP5_UNIVERSE_LOG_PATH"
        fi
      else
        echo "[run_all] Step5b skipped; Step5 did not run."
      fi
    else
      echo "[run_all] Step5b disabled via RUN_STEP5B=0"
    fi

    # Technical Indicators (SMA20/50/200 + RSI14)
    if [ "$RUN_STEP_TI" = "1" ]; then
      TI_SCRIPT="$ROOT_DIR/../market_data/scripts/postgres/av_technical_indicators_daily.py"
      if [ -f "$TI_SCRIPT" ]; then
        if ! "$PY" "$TI_SCRIPT" \
          --from-status-ok \
          --status-table av_ohlcv_ticker_status \
          --indicator-status-table av_technical_indicators_ticker_status \
          --table av_technical_indicators_daily \
          --interval daily \
          --series-type close \
          --workers "${QM_WORKERS_API}" \
          --rpm "${AV_RPM:-550}" \
          --batch-size 100 \
          --asof-date "$RUN_DATE"; then
          echo "[run_all] WARN: technical indicators step failed; continuing."
        fi
      else
        echo "[run_all] WARN: technical indicators script missing: $TI_SCRIPT"
      fi
    else
      echo "[run_all] Technical indicators disabled via RUN_STEP_TI=0"
    fi

    # Step 6: Risk Invalidation
    if [ "$RUN_STEP6" = "1" ]; then
      STEP5_T1="$STEP5_T1_LATEST"
      STEP5_T2="$STEP5_T2_LATEST"
      if [ -n "${STEP5_V6_T1:-}" ] && [ -f "$STEP5_V6_T1" ]; then
        STEP5_T1="$STEP5_V6_T1"
      fi
      if [ -n "${STEP5_V6_T2:-}" ] && [ -f "$STEP5_V6_T2" ]; then
        STEP5_T2="$STEP5_V6_T2"
      fi
      STEP6_PIDS=()
      if [ -n "$STEP5_T1" ]; then
        run_and_log_step core_step06_t1 "$PY" "$ROOT_DIR/scripts/step6_risk_invalidation.py" \
          --in-csv "$STEP5_T1" \
          --out-dir "$CORE_OUT_DIR" \
          --cache-dir "$ROOT_DIR/data/cache/ohlcv" \
          --account-size 10000 \
          --risk-pct 0.005 \
          --max-hold-days 20 \
          --vwap-accept-bars 2 \
          --vwap-buffer-atr 0.10 \
          --range-fail-days 3 \
          --range-fail-buffer-atr 0.25 \
          --atr-stop-mult 2.0 \
          --dead-bars 5 \
          --dead-vol-mult 0.7 \
          --trail-start-r 1.5 \
          --trail-lock-r 0.75 \
          --tag LIVE_MIXED \
          --allow-long 1 \
          --allow-short 1 \
          --allow-latent 1 \
          --allow-breakout 1 \
          --verbose &
        STEP6_PIDS+=($!)
      fi
      if [ -n "$STEP5_T2" ]; then
        run_and_log_step core_step06_t2 "$PY" "$ROOT_DIR/scripts/step6_risk_invalidation.py" \
          --in-csv "$STEP5_T2" \
          --out-dir "$CORE_OUT_DIR" \
          --cache-dir "$ROOT_DIR/data/cache/ohlcv" \
          --account-size 10000 \
          --risk-pct 0.005 \
          --max-hold-days 20 \
          --vwap-accept-bars 2 \
          --vwap-buffer-atr 0.10 \
          --range-fail-days 3 \
          --range-fail-buffer-atr 0.25 \
          --atr-stop-mult 2.0 \
          --dead-bars 5 \
          --dead-vol-mult 0.7 \
          --trail-start-r 1.5 \
          --trail-lock-r 0.75 \
          --tag LIVE_MIXED \
          --allow-long 1 \
          --allow-short 1 \
          --allow-latent 1 \
          --allow-breakout 1 \
          --verbose &
        STEP6_PIDS+=($!)
      fi
      if [ "${#STEP6_PIDS[@]}" -gt 0 ]; then
        wait_for_jobs "${STEP6_PIDS[@]}" || fail_run "Step6 risk invalidation failed"
      fi
    fi

    # Step 7: Allocator
    if [ "$RUN_STEP7" = "1" ]; then
      STEP5_T1="$STEP5_T1_LATEST"
      STEP5_T2="$STEP5_T2_LATEST"
      if [ -n "${STEP5_V6_T1:-}" ] && [ -f "$STEP5_V6_T1" ]; then
        STEP5_T1="$STEP5_V6_T1"
      fi
      if [ -n "${STEP5_V6_T2:-}" ] && [ -f "$STEP5_V6_T2" ]; then
        STEP5_T2="$STEP5_V6_T2"
      fi
      STEP7_ALLOC_EXTRA_ARGS=()
      if [ "$STEP7_WRITE_TRADE_SHEET" != "1" ]; then
        STEP7_ALLOC_EXTRA_ARGS+=(--no-trade-sheet-output)
      fi
      STEP7_NIGHTLY_GATE_ARGS=()
      if [ "$STEP7_NIGHTLY_DISABLE_SLIPPAGE_CAP" = "1" ]; then
        STEP7_NIGHTLY_GATE_ARGS+=(--disable-slippage-cap)
      fi
      if [ "$STEP7_NIGHTLY_DISABLE_VWAP_GATE" = "1" ]; then
        STEP7_NIGHTLY_GATE_ARGS+=(--disable-vwap-gate)
      fi
      STEP7_PIDS=()
      if [ -n "$STEP5_T1" ]; then
        run_and_log_step core_step07_t1 "$PY" "$ROOT_DIR/scripts/step7_rank_allocator.py" \
          --in-csv "$STEP5_T1" \
          --out-dir "$CORE_OUT_DIR" \
          --equity 50000 \
          --side BOTH \
          --risk-pct 0.0075 \
          --no-blocked-output \
          --no-step7b \
          --regime-csv "$STEP4_LATEST" \
          ${STEP7_NIGHTLY_GATE_ARGS[@]+"${STEP7_NIGHTLY_GATE_ARGS[@]}"} \
          ${STEP7_ALLOC_EXTRA_ARGS[@]+"${STEP7_ALLOC_EXTRA_ARGS[@]}"} \
          --verbose &
        STEP7_PIDS+=($!)
      fi
      if [ -n "$STEP5_T2" ]; then
        run_and_log_step core_step07_t2 "$PY" "$ROOT_DIR/scripts/step7_rank_allocator.py" \
          --in-csv "$STEP5_T2" \
          --out-dir "$CORE_OUT_DIR" \
          --equity 50000 \
          --side BOTH \
          --risk-pct 0.0075 \
          --no-blocked-output \
          --no-step7b \
          --regime-csv "$STEP4_LATEST" \
          ${STEP7_NIGHTLY_GATE_ARGS[@]+"${STEP7_NIGHTLY_GATE_ARGS[@]}"} \
          ${STEP7_ALLOC_EXTRA_ARGS[@]+"${STEP7_ALLOC_EXTRA_ARGS[@]}"} \
          --verbose &
        STEP7_PIDS+=($!)
      fi
      if [ "${#STEP7_PIDS[@]}" -gt 0 ]; then
        wait_for_jobs "${STEP7_PIDS[@]}" || fail_run "Step7 allocator failed"
      fi

      if [ "$RUN_STEP7_CORE_EMAIL" = "1" ]; then
        run_and_log_step core_step07_email "$PY" "$ROOT_DIR/../utilities/generate_honeydew_core_orders_report.py" \
          --out-dir "$CORE_OUT_DIR" \
          --asof-date "$RUN_DATE" \
          --verbose || echo "[run_all] WARN: HoneyDew core orders email failed"
      fi
    fi

    if [ "$RUN_CORE_MINIMAL_OUTPUTS" = "1" ]; then
      prune_core_outputs_minimal
    fi

    CORE_END_TS="$(date +%s)"
    echo "[run_all] Core duration: $((CORE_END_TS - CORE_START_TS))s"
fi

# --- SNIPER BLOCK (Intraday) ---
if [ "$RUN_SNIPER_BLOCK" = "1" ]; then
  SNIPER_START_TS="$(date +%s)"
  mkdir -p "$SNIPER_OUT_DIR"
  echo "[run_all] Starting Sniper Run @ $RUN_HHMM..."
  STEP97_SIGNAL_INPUT="${STEP97_SIGNAL_INPUT:-$TAPE_DIR/step05_v6.parquet}"
  if [ ! -f "$STEP97_SIGNAL_INPUT" ]; then
    STEP97_SIGNAL_INPUT="$STEP5B_HISTORY_PATH"
    [ -f "$STEP5B_ACTIVE_PATH" ] && STEP97_SIGNAL_INPUT="$STEP5B_ACTIVE_PATH"
  fi
  STEP97_TICKERS_FILE="${STEP97_TICKERS_FILE:-$ROOT_DIR/data/signals/step97_intraday_tickers.parquet}"
  STEP97_TI_TABLE="${STEP97_TI_TABLE:-av_technical_indicators_daily}"

  # Build rolling intraday ticker list on each run and overwrite a single stable artifact.
  echo "[run_all] Building intraday ticker list: $STEP97_TICKERS_FILE (source: $STEP97_SIGNAL_INPUT)"
  BUILD_TICKERS_CMD=(
    "$PY" "$ROOT_DIR/scripts/step97_hd_download_options.py"
    --source alphavantage
    --build-rolling
    --build-rolling-only
    --rolling-bdays 10
    --top-n 200
    --step5b-history "$STEP97_SIGNAL_INPUT"
    --rolling-out "$STEP97_TICKERS_FILE"
    --date "$RUN_DATE"
  )
  if [ "${STEP97_USE_TI_FILTER}" = "1" ]; then
    BUILD_TICKERS_CMD+=(--use-ti-filter --ti-table "$STEP97_TI_TABLE")
  else
    echo "[run_all] Step97 TI filter disabled; using plain rolling 10d ticker list."
  fi
  "${BUILD_TICKERS_CMD[@]}" || fail_run "Failed to build intraday ticker list ($STEP97_TICKERS_FILE)"
  require_file "$STEP97_TICKERS_FILE" "step97_intraday_tickers"

  if [ "${SNIPER_ORCH_MODE:-legacy}" = "unified" ]; then
    UNIFIED_CMD=(
      "$PY" "$ROOT_DIR/scripts/sniper_unified_runner.py"
      --date "$RUN_DATE"
      --top-n 200
      --tickers-file "$STEP97_TICKERS_FILE"
      --step5b-history "$STEP97_SIGNAL_INPUT"
      --intraday-provider "$NON_DAILY_SOURCE"
      --intraday-source "${STEP99_INTRADAY_SOURCE:-db}"
      --step97-max-inflight "${STEP97_MAX_INFLIGHT:-4}"
      --step97-max-attempts "${STEP97_MAX_ATTEMPTS:-3}"
      --step97-backoff-base-seconds "${STEP97_BACKOFF_BASE_SECONDS:-1.0}"
      --step97-sleep-cap-seconds "${STEP97_SLEEP_CAP_SECONDS:-20.0}"
    )
    if [ "${RUN_SNIPER_INTRADAY_RAW_PULL:-0}" != "1" ]; then
      UNIFIED_CMD+=(--skip-intraday-pull)
    fi
    UNIFIED_CMD+=(--step97-workers "${STEP97_WORKERS:-${QM_WORKERS_API}}")
    if [ "${STEP97_REQUESTS_PER_MINUTE:-0}" -gt 0 ]; then
      UNIFIED_CMD+=(--step97-requests-per-minute "${STEP97_REQUESTS_PER_MINUTE:-0}")
    fi
    "${UNIFIED_CMD[@]}"

    SNAP_HHMM="$(resolve_step97_hhmm_from_db "$RUN_DATE" "$RUN_HHMM")"
    [ -n "$SNAP_HHMM" ] || fail_run "Unified runner found no Step97 snapshot HHMM in Postgres for $RUN_DATE"
    echo "[run_all] Resolved Step97 snapshot HHMM from Postgres: $SNAP_HHMM"

    STEP98_FEATURES="$ROOT_DIR/data/processed/options_features/alphavantage/$RUN_DATE/features_${RUN_DATE}_${SNAP_HHMM}.parquet"
    [ -f "$STEP98_FEATURES" ] || STEP98_FEATURES="$(latest_file "$ROOT_DIR/data/processed/options_features/alphavantage/$RUN_DATE" "features_${RUN_DATE}_*.parquet")"
    [ -n "$STEP98_FEATURES" ] || fail_run "Unified runner produced no Step98 features for $RUN_DATE"
    require_file "$STEP98_FEATURES" "step98_features"

    STEP99_SNAP="$ROOT_DIR/data/gates/step99/latest_snap.parquet"
    require_file "$STEP99_SNAP" "step99_latest_snap"
    require_file "$ROOT_DIR/data/live/step114/signals/latest_candidates.csv" "step114_latest_candidates"
    require_file "$ROOT_DIR/data/live/step114/signals/latest_actions.csv" "step114_latest_actions"
    require_file "$ROOT_DIR/data/live/step114/state/active_positions.csv" "step114_active_positions"
  else
    # Step 97: Options
    STEP97_CMD=(
      "$PY" "$ROOT_DIR/scripts/step97_hd_download_options.py"
      --source alphavantage --top-n 200
      --tickers-file "$STEP97_TICKERS_FILE"
      --max-inflight "${STEP97_MAX_INFLIGHT:-4}"
      --max-attempts "${STEP97_MAX_ATTEMPTS:-3}"
      --backoff-base-seconds "${STEP97_BACKOFF_BASE_SECONDS:-1.0}"
      --sleep-cap-seconds "${STEP97_SLEEP_CAP_SECONDS:-20.0}"
    )
    STEP97_CMD+=(--workers "${STEP97_WORKERS:-${QM_WORKERS_API}}")
    if [ "${STEP97_WRITE_RAW:-0}" != "1" ]; then
      STEP97_CMD+=(--no-raw)
    fi
    if [ "${STEP97_REQUESTS_PER_MINUTE:-0}" -gt 0 ]; then
      STEP97_CMD+=(--requests-per-minute "${STEP97_REQUESTS_PER_MINUTE:-0}")
    fi
    "${STEP97_CMD[@]}"

    STEP97_ROLLING="$STEP97_TICKERS_FILE"
    require_file "$STEP97_ROLLING" "step97_rolling_tickers"

    SNAP_HHMM="$(resolve_step97_hhmm_from_db "$RUN_DATE" "$RUN_HHMM")"
    [ -n "$SNAP_HHMM" ] || fail_run "Step97 found no snapshot HHMM in Postgres for $RUN_DATE"
    echo "[run_all] Resolved Step97 snapshot HHMM from Postgres: $SNAP_HHMM"

    if [ "${RUN_SNIPER_INTRADAY_RAW_PULL:-0}" = "1" ]; then
      echo "[run_all] WARN: RUN_SNIPER_INTRADAY_RAW_PULL=1 requested, but raw intraday pull has been removed. Using Postgres intraday data."
    fi

    # Step 98: Scan
    "$PY" "$ROOT_DIR/scripts/step98_hd_options_scan.py" --asof-date "$RUN_DATE" --asof-hhmm "$SNAP_HHMM" --snapshot-source auto --intraday-provider "$NON_DAILY_SOURCE"
    EXPECTED_STEP98_FEATURES="$ROOT_DIR/data/processed/options_features/alphavantage/$RUN_DATE/features_${RUN_DATE}_${SNAP_HHMM}.parquet"
    STEP98_FEATURES="$EXPECTED_STEP98_FEATURES"
    [ -f "$STEP98_FEATURES" ] || STEP98_FEATURES="$(latest_file "$ROOT_DIR/data/processed/options_features/alphavantage/$RUN_DATE" "features_${RUN_DATE}_*.parquet")"
    [ -n "$STEP98_FEATURES" ] || fail_run "Step98 produced no features for $RUN_DATE"
    if [ "$STEP98_FEATURES" != "$EXPECTED_STEP98_FEATURES" ]; then
      echo "[run_all] WARN: expected Step98 features $EXPECTED_STEP98_FEATURES not found; using latest available $(basename "$STEP98_FEATURES")"
    fi
    require_file "$STEP98_FEATURES" "step98_features"

    # Step 99: Gate
    "$PY" "$ROOT_DIR/scripts/step99_gamma_gate.py" --intraday-provider "$NON_DAILY_SOURCE" --intraday-source "${STEP99_INTRADAY_SOURCE:-db}"
    STEP99_SNAP="$ROOT_DIR/data/gates/step99/latest_snap.parquet"
    require_file "$STEP99_SNAP" "step99_latest_snap"

    # Step 114: Engine (Writes to live/ AND outputs/sniper/HHMM)
    # Operator lock: keep execution mode BOTH unless explicitly approved.
    require_file "$STEP114_CONFIG_FILE" "step114_config_file"
    "$PY" "$ROOT_DIR/scripts/step114_dual_sniper_engine.py" \
      --mode live \
      --config-file "$STEP114_CONFIG_FILE" \
      --snapshot-file "$STEP99_SNAP" \
      --execution-mode BOTH
    require_file "$ROOT_DIR/data/live/step114/signals/latest_candidates.csv" "step114_latest_candidates"
    require_file "$ROOT_DIR/data/live/step114/signals/latest_actions.csv" "step114_latest_actions"
    require_file "$ROOT_DIR/data/live/step114/state/active_positions.csv" "step114_active_positions"
  fi
  
  # Step 4 (Intraday): Update Market Regime & Fetch News Sentiment for candidates
  # Only run at specific times (match LeapFrog) OR if a new entry signal just triggered
  SHOULD_RUN_STEP4=0
  if [[ "$RUN_HHMM" == "0930" || "$RUN_HHMM" == "1200" || "$RUN_HHMM" == "1530" ]]; then
      SHOULD_RUN_STEP4=1
  fi

  TICKER_RAW=$("$PY" "$ROOT_DIR/scripts/tools/extract_active_tickers.py")
  
  if [[ "$TICKER_RAW" == *"NEW_SIGNAL_DETECTED"* ]]; then
      SHOULD_RUN_STEP4=1
      TICKERS=$(echo "$TICKER_RAW" | cut -d'|' -f2)
  else
      TICKERS="$TICKER_RAW"
  fi

  if [ "$SHOULD_RUN_STEP4" = "1" ]; then
      echo "[run_all] Running Scheduled/Signal-Triggered Intraday Market Regime & News for: ${TICKERS:-None}"
      "$PY" "$ROOT_DIR/scripts/step4_market_regime.py" \
        --out-dir "$SNIPER_OUT_DIR" --source "$NON_DAILY_SOURCE" --source-order "$SHARED_OHLCV_SOURCE_ORDER" --tickers "$TICKERS" \
        --verbose
      # Also copy to core for the report generator to find the absolute latest easily
      cp -f "$SNIPER_OUT_DIR"/step4_market_regime_*.csv "$CORE_OUT_DIR/" 2>/dev/null || true
      cp -f "$SNIPER_OUT_DIR"/step4_news_sentiment_*.csv "$CORE_OUT_DIR/" 2>/dev/null || true
  else
      echo "[run_all] Skipping Intraday Step 4 (Next scheduled run: 1200 or 1530, no new signals detected)"
  fi

  # Copy latest results to the sniper timestamp folder for history
  cp -f "$ROOT_DIR/data/live/step114/signals/latest_actions.csv" "$SNIPER_OUT_DIR/step114_actions.csv" 2>/dev/null || true
  cp -f "$ROOT_DIR/data/live/step114/signals/latest_candidates.csv" "$SNIPER_OUT_DIR/step114_candidates.csv" 2>/dev/null || true
  SNIPER_END_TS="$(date +%s)"
  echo "[run_all] Sniper duration: $((SNIPER_END_TS - SNIPER_START_TS))s"
fi

# --- CORE INTRADAY STEP7 BLOCK (independent from Sniper) ---
if [ "$RUN_STEP7_INTRADAY" = "1" ]; then
  echo "[run_all] Starting Step7 Core Intraday Recheck @ $RUN_HHMM..."
  if [ "$RUN_STEP4_INTRADAY" = "1" ]; then
    echo "[run_all] Refreshing intraday Step4 regime/news for core..."
    TICKER_RAW_CORE=$("$PY" "$ROOT_DIR/scripts/tools/extract_active_tickers.py" 2>/dev/null || true)
    if [[ "$TICKER_RAW_CORE" == *"NEW_SIGNAL_DETECTED"* ]]; then
      TICKERS_CORE=$(echo "$TICKER_RAW_CORE" | cut -d'|' -f2)
    else
      TICKERS_CORE="$TICKER_RAW_CORE"
    fi
    "$PY" "$ROOT_DIR/scripts/step4_market_regime.py" \
      --out-dir "$CORE_OUT_DIR" \
      --source "$NON_DAILY_SOURCE" \
      --source-order "$SHARED_OHLCV_SOURCE_ORDER" \
      --tickers "$TICKERS_CORE" \
      --verbose || echo "[run_all] WARN: intraday Step4 refresh failed; continuing with latest cached regime."
  fi
  STEP5_SIG_T1="$(latest_file "$CORE_OUT_DIR" "step5_entry_*_T1_v6e.csv")"
  STEP5_SIG_T2="$(latest_file "$CORE_OUT_DIR" "step5_entry_*_T2_v6e.csv")"
  [ -n "$STEP5_SIG_T1" ] || STEP5_SIG_T1="$(latest_file "$CORE_OUT_DIR" "step5_entry_*_T1.csv")"
  [ -n "$STEP5_SIG_T2" ] || STEP5_SIG_T2="$(latest_file "$CORE_OUT_DIR" "step5_entry_*_T2.csv")"
  STEP4_INTRADAY_REGIME="$(latest_file "$CORE_OUT_DIR" "step4_market_regime_*.csv")"

  STEP7_CORE_CMD=(
    "$PY" "$ROOT_DIR/scripts/step7_core_recheck.py"
    --output-root "$STEP7_CORE_LIVE_ROOT"
    --equity 50000
    --risk-pct 0.0075
    --side BOTH
    --slippage-cap-pct 0.03
    --slippage-atr-mult 1.5
    --fail-windows 2
    --intraday-lookback-hours 6
    --verbose
  )
  if [ -n "$STEP4_INTRADAY_REGIME" ]; then
    STEP7_CORE_CMD+=(--regime-csv "$STEP4_INTRADAY_REGIME")
  fi
  if [ -n "$STEP5_SIG_T1" ]; then
    STEP7_CORE_CMD+=(--in-csv "$STEP5_SIG_T1")
  fi
  if [ -n "$STEP5_SIG_T2" ]; then
    STEP7_CORE_CMD+=(--in-csv "$STEP5_SIG_T2")
  fi

  if [ -z "$STEP5_SIG_T1" ] && [ -z "$STEP5_SIG_T2" ]; then
    echo "[run_all] WARN: Step7 intraday skipped (no step5_entry_*_T1/T2 files in $CORE_OUT_DIR)"
  else
    "${STEP7_CORE_CMD[@]}"
    update_v6_dynamic_priorities
    cp -f "$STEP7_CORE_LIVE_ROOT/signals/latest_actions.csv" "$SNIPER_OUT_DIR/step7_core_actions.csv" 2>/dev/null || true
    cp -f "$STEP7_CORE_LIVE_ROOT/signals/latest_candidates.csv" "$SNIPER_OUT_DIR/step7_core_candidates.csv" 2>/dev/null || true
  fi
fi

# --- COMBINED FINAL SIGNAL LEDGER (Step7 Core + Step114) ---
if [ "$RUN_COMBINED_SIGNAL_LEDGER" = "1" ]; then
  echo "[run_all] Refreshing combined HoneyDew active ledger..."
  run_and_log_step combined_active_ledger "$PY" "$ROOT_DIR/scripts/tools/build_combined_signal_ledger.py" \
    --out-csv "$FINAL_SIGNALS_COMBINED_CSV" \
    --out-parquet "$FINAL_SIGNALS_COMBINED_PARQUET" \
    --open-only \
    --verbose || echo "[run_all] WARN: combined active ledger refresh failed"
fi

echo "[run_all] Run Complete."
