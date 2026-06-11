#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="${PYTHON_BIN:-/usr/local/bin/python3}"

# Prevent overlapping RV runs from trampling outputs.
LOCK_DIR="$ROOT_DIR/data/live/.rv_run_lock"

acquire_run_lock() {
  mkdir -p "$(dirname "$LOCK_DIR")"
  if mkdir "$LOCK_DIR" 2>/dev/null; then
    echo "$$" > "$LOCK_DIR/pid"
    date '+%Y-%m-%d %H:%M:%S' > "$LOCK_DIR/started_at"
    return 0
  fi

  local prior_pid=""
  if [ -f "$LOCK_DIR/pid" ]; then
    prior_pid="$(cat "$LOCK_DIR/pid" 2>/dev/null || true)"
  fi

  if [ -n "$prior_pid" ] && kill -0 "$prior_pid" 2>/dev/null; then
    echo "[rv run_all] Another RV run is active (pid=$prior_pid). Skipping this invocation."
    exit 0
  fi

  echo "[rv run_all] Stale lock detected at $LOCK_DIR; recovering."
  rm -rf "$LOCK_DIR" 2>/dev/null || true
  if mkdir "$LOCK_DIR" 2>/dev/null; then
    echo "$$" > "$LOCK_DIR/pid"
    date '+%Y-%m-%d %H:%M:%S' > "$LOCK_DIR/started_at"
    return 0
  fi
  echo "[rv run_all] ERROR: unable to acquire run lock at $LOCK_DIR"
  exit 1
}

release_run_lock() {
  if [ -d "$LOCK_DIR" ]; then
    local lock_pid=""
    lock_pid="$(cat "$LOCK_DIR/pid" 2>/dev/null || true)"
    if [ -z "$lock_pid" ] || [ "$lock_pid" = "$$" ]; then
      rm -rf "$LOCK_DIR" 2>/dev/null || true
    fi
  fi
}

acquire_run_lock
trap 'release_run_lock' EXIT INT TERM

# Keep legacy cache namespace isolated while using shared cache->db->vendor accessors.
LEGACY_OHLCV_CACHE_DIR="${LEGACY_OHLCV_CACHE_DIR:-$ROOT_DIR/../HoneyDew/data/cache/ohlcv}"
LEGACY_MARKET_RAW_CACHE_DIR="${LEGACY_MARKET_RAW_CACHE_DIR:-$ROOT_DIR/../HoneyDew/data/raw/market_raw}"
export QM_OHLCV_DAILY_CACHE_DIR="${QM_OHLCV_DAILY_CACHE_DIR:-$LEGACY_OHLCV_CACHE_DIR}"
RUN_STEP0_DOWNLOAD="${RUN_STEP0_DOWNLOAD:-0}"
RUN_ASOF_DATE="${RUN_ASOF_DATE:-}"
RUN_STEP7="${RUN_STEP7:-1}"
RUN_STEP7_CORE_EMAIL="${RUN_STEP7_CORE_EMAIL:-1}"
RUN_STEP7C_INTRADAY="${RUN_STEP7C_INTRADAY:-0}"
RUN_ARCHIVE="${RUN_ARCHIVE:-0}"              # 1=archive outputs snapshot before refresh
RUN_ARCHIVE_STRICT="${RUN_ARCHIVE_STRICT:-0}" # 1=fail run if archive parquet conversion fails
RV_PROFILE="${RV_PROFILE:-EXPLOSIVE}"        # EXPLOSIVE|BALANCED (legacy behavior)
RV_LANE="$(echo "${RV_LANE:-canonical}" | tr '[:upper:]' '[:lower:]')"  # canonical|fast
LEGACY_CORE_REPORT_LABEL="${LEGACY_CORE_REPORT_LABEL:-HoneyDew Legacy Core}"
LEGACY_STEP2_WORKERS_T1="${LEGACY_STEP2_WORKERS_T1:-8}"
LEGACY_STEP2_WORKERS_T2="${LEGACY_STEP2_WORKERS_T2:-10}"
LEGACY_STEP2_PAUSE_SEC="${LEGACY_STEP2_PAUSE_SEC:-0.0}"
LEGACY_STEP2_DUMP_RAW="${LEGACY_STEP2_DUMP_RAW:-0}"
LEGACY_STEP2_MAX_STALE_BDAYS="${LEGACY_STEP2_MAX_STALE_BDAYS:-3}"
LEGACY_STEP3_WORKERS_T1="${LEGACY_STEP3_WORKERS_T1:-8}"
LEGACY_STEP3_WORKERS_T2="${LEGACY_STEP3_WORKERS_T2:-10}"
LEGACY_STEP3_PAUSE_SEC="${LEGACY_STEP3_PAUSE_SEC:-0.0}"
LEGACY_STEP5_WORKERS_T1="${LEGACY_STEP5_WORKERS_T1:-6}"
LEGACY_STEP5_WORKERS_T2="${LEGACY_STEP5_WORKERS_T2:-6}"
LEGACY_STEP5_PAUSE_SEC="${LEGACY_STEP5_PAUSE_SEC:-0.0}"
STEP7_WATCH_TAIL_IF_NO_ENTRY="${STEP7_WATCH_TAIL_IF_NO_ENTRY:-5}"
LEGACY_STEP7C_WORKERS="${LEGACY_STEP7C_WORKERS:-3}"
LEGACY_STEP7C_RETAIN_DAYS="${LEGACY_STEP7C_RETAIN_DAYS:-30}"
LEGACY_STEP7C_ROLLING_DAYS="${LEGACY_STEP7C_ROLLING_DAYS:-2}"
LEGACY_STEP7C_STALE_MIN_5M="${LEGACY_STEP7C_STALE_MIN_5M:-10}"
LEGACY_STEP7C_STALE_MIN_15M="${LEGACY_STEP7C_STALE_MIN_15M:-20}"
LEGACY_STEP7C_MARK_MAX_AGE="${LEGACY_STEP7C_MARK_MAX_AGE:-15}"
LEGACY_STEP7C_MAX_WATCH="${LEGACY_STEP7C_MAX_WATCH:-20}"
LEGACY_STEP7C_CACHE_ONLY="${LEGACY_STEP7C_CACHE_ONLY:-0}"
STEP4_SOURCE="${STEP4_SOURCE:-alphavantage}"
STEP1_MODE="${STEP1_MODE:-RV_LIVE}"  # RV|RV_LIVE|ATS
STEP1_UNIVERSE_FILE="${STEP1_UNIVERSE_FILE:-$ROOT_DIR/../market_data/processed/tickers/ticker_universe.txt}"
STEP1_MANUAL_TICKERS_FILE="${STEP1_MANUAL_TICKERS_FILE:-}"
STEP1_HISTORICAL_REPLAY_MODE="${STEP1_HISTORICAL_REPLAY_MODE:-1}"
STEP1_USE_DB_UNIVERSE_ON_HIST="${STEP1_USE_DB_UNIVERSE_ON_HIST:-1}"
STEP1_SOURCE_ORDER="${STEP1_SOURCE_ORDER:-db,cache,vendor}"
STEP1_SOURCE_ORDER_HIST="${STEP1_SOURCE_ORDER_HIST:-db,cache}"
STEP1_RV_MAX_UNIVERSE="${STEP1_RV_MAX_UNIVERSE:-9000}"
STEP1_RV_MAX_CANDIDATES_T1="${STEP1_RV_MAX_CANDIDATES_T1:-300}"
STEP1_RV_MAX_CANDIDATES_T2="${STEP1_RV_MAX_CANDIDATES_T2:-500}"
STEP1_RV_INCLUDE_WATCH="${STEP1_RV_INCLUDE_WATCH:-1}"
STEP1_RV_CACHE_DIR="${STEP1_RV_CACHE_DIR:-$ROOT_DIR/../HoneyDew/data/cache/ohlcv}"
STEP1_RV_WORKERS_T1="${STEP1_RV_WORKERS_T1:-8}"
STEP1_RV_WORKERS_T2="${STEP1_RV_WORKERS_T2:-10}"
STEP1_RV_MAX_STALE_BDAYS="${STEP1_RV_MAX_STALE_BDAYS:-3}"
STEP1_RV_FEATURE_SOURCE="${STEP1_RV_FEATURE_SOURCE:-}"
STEP1_RV_INTRADAY_LOOKBACK_DAYS="${STEP1_RV_INTRADAY_LOOKBACK_DAYS:-20}"
STEP1_RV_INTRADAY_INTERVAL="${STEP1_RV_INTRADAY_INTERVAL:-15m}"
STEP1_RV_INTRADAY_PREFILTER_TOP_N="${STEP1_RV_INTRADAY_PREFILTER_TOP_N:-2200}"
STEP1_RV_INTRADAY_PREFILTER_RELVOL_MIN="${STEP1_RV_INTRADAY_PREFILTER_RELVOL_MIN:-1.10}"
STEP1_RV_INTRADAY_PREFILTER_ZVOL_MIN="${STEP1_RV_INTRADAY_PREFILTER_ZVOL_MIN:-0.25}"
STEP1_RV_INTRADAY_PREFILTER_MIN_COVERAGE="${STEP1_RV_INTRADAY_PREFILTER_MIN_COVERAGE:-0.20}"
STEP1_RV_INTRADAY_HARD_MIN_COVERAGE="${STEP1_RV_INTRADAY_HARD_MIN_COVERAGE:-0.00}"
STEP1_RV_INTRADAY_LOW_COVERAGE_MODE="${STEP1_RV_INTRADAY_LOW_COVERAGE_MODE:-fallback_daily}"
STEP1_RV_INTRADAY_RETRY_SOURCE_ORDER="${STEP1_RV_INTRADAY_RETRY_SOURCE_ORDER:-}"
STEP1_RV_INTRADAY_RETRY_PROBE_TOP_N="${STEP1_RV_INTRADAY_RETRY_PROBE_TOP_N:-250}"
STEP1_RV_INTRADAY_SOURCE_ORDER="${STEP1_RV_INTRADAY_SOURCE_ORDER:-db,cache}"
STEP1_RV_INTRADAY_PROVIDERS="${STEP1_RV_INTRADAY_PROVIDERS:-alphavantage}"
STEP1_RV_ATS_MODE="${STEP1_RV_ATS_MODE:-best}"
STEP1_RV_ATS_CAP="${STEP1_RV_ATS_CAP:-}"
STEP1_RV_ATS_MIN_HISTORY="${STEP1_RV_ATS_MIN_HISTORY:-}"
STEP1_RV_ATS_CONF_K="${STEP1_RV_ATS_CONF_K:-}"
STEP1_ENFORCE_DISJOINT_TIERS="${STEP1_ENFORCE_DISJOINT_TIERS:-1}"
STEP1_T2_MIN_ROWS_AFTER_RESIDUAL="${STEP1_T2_MIN_ROWS_AFTER_RESIDUAL:-0}"
RV_ABORT_ON_EMPTY_STEP1="${RV_ABORT_ON_EMPTY_STEP1:-1}"
STEP7_RANK_W_SQUEEZE="${STEP7_RANK_W_SQUEEZE:-0.10}"
STEP7_SQUEEZE_TURNOVER_CAP="${STEP7_SQUEEZE_TURNOVER_CAP:-0.12}"
STEP7_SQUEEZE_MIN_DOLLAR_VOL="${STEP7_SQUEEZE_MIN_DOLLAR_VOL:-1500000}"
STEP7_SQUEEZE_MAX_ATR_PCT="${STEP7_SQUEEZE_MAX_ATR_PCT:-0.18}"
RV_OHLCV_SOURCE_ORDER="${RV_OHLCV_SOURCE_ORDER:-db,cache,vendor}"
RV_OHLCV_SOURCE_ORDER_HIST="${RV_OHLCV_SOURCE_ORDER_HIST:-db,cache}"
QM_OHLCV_DISABLE_YAHOO="${QM_OHLCV_DISABLE_YAHOO:-1}"
export QM_OHLCV_DISABLE_YAHOO

# Step2/Step5 profile knobs: explicit defaults by profile, still overridable by env.
if [ "$RV_PROFILE" = "EXPLOSIVE" ]; then
  if [ -z "$STEP1_RV_ATS_CAP" ]; then STEP1_RV_ATS_CAP=0.10; fi
  if [ -z "$STEP1_RV_ATS_MIN_HISTORY" ]; then STEP1_RV_ATS_MIN_HISTORY=8; fi
  if [ -z "$STEP1_RV_ATS_CONF_K" ]; then STEP1_RV_ATS_CONF_K=12; fi

  STEP2_T1_MIN_ADV_USD="${STEP2_T1_MIN_ADV_USD:-750000}"
  STEP2_T1_MIN_ATR_PCT="${STEP2_T1_MIN_ATR_PCT:-0.012}"
  STEP2_T1_MAX_ATR_PCT="${STEP2_T1_MAX_ATR_PCT:-0.14}"
  STEP2_T1_MIN_VOL_PERSIST="${STEP2_T1_MIN_VOL_PERSIST:-0.40}"
  STEP2_T1_MIN_CAPABILITY="${STEP2_T1_MIN_CAPABILITY:-0.15}"

  STEP2_T2_MIN_ADV_USD="${STEP2_T2_MIN_ADV_USD:-500000}"
  STEP2_T2_MIN_ATR_PCT="${STEP2_T2_MIN_ATR_PCT:-0.012}"
  STEP2_T2_MAX_ATR_PCT="${STEP2_T2_MAX_ATR_PCT:-0.18}"
  STEP2_T2_MIN_VOL_PERSIST="${STEP2_T2_MIN_VOL_PERSIST:-0.35}"
  STEP2_T2_MIN_CAPABILITY="${STEP2_T2_MIN_CAPABILITY:-0.12}"

  STEP1_RV_MIN_PRICE_T1="${STEP1_RV_MIN_PRICE_T1:-0.75}"
  STEP1_RV_MIN_PRICE_T2="${STEP1_RV_MIN_PRICE_T2:-0.75}"
  STEP1_RV_MIN_ADV_USD_T1="${STEP1_RV_MIN_ADV_USD_T1:-1000000}"
  STEP1_RV_MIN_ADV_USD_T2="${STEP1_RV_MIN_ADV_USD_T2:-1000000}"
  STEP1_RV_MIN_ATR_PCT="${STEP1_RV_MIN_ATR_PCT:-0.008}"
  STEP1_RV_MAX_ATR_PCT="${STEP1_RV_MAX_ATR_PCT:-0.30}"
  STEP1_RV_MIN_MARKET_CAP="${STEP1_RV_MIN_MARKET_CAP:-25000000}"
  STEP1_RV_STRICT_MARKET_CAP="${STEP1_RV_STRICT_MARKET_CAP:-0}"

  STEP5_T1_BREAKOUT_RANGE_MAX_PCT="${STEP5_T1_BREAKOUT_RANGE_MAX_PCT:-0.25}"
  STEP5_T1_CONS_BARS="${STEP5_T1_CONS_BARS:-8}"
  STEP5_T1_ACCEPT_CLOSES="${STEP5_T1_ACCEPT_CLOSES:-1}"
  STEP5_T1_VOL_MULT="${STEP5_T1_VOL_MULT:-1.05}"
  STEP5_T1_VWAP_PIN_PCT="${STEP5_T1_VWAP_PIN_PCT:-0.006}"
  STEP5_T1_RANGE_MAX_PCT="${STEP5_T1_RANGE_MAX_PCT:-0.22}"
  STEP5_T1_VOL_BUILD_MULT="${STEP5_T1_VOL_BUILD_MULT:-1.00}"
  STEP5_T1_LATENT_VWAP_MIN="${STEP5_T1_LATENT_VWAP_MIN:-0.005}"
  STEP5_T1_LATENT_COMPRESSION_MIN="${STEP5_T1_LATENT_COMPRESSION_MIN:-8}"
  STEP5_T1_LATENT_VOLPERSIST_MIN="${STEP5_T1_LATENT_VOLPERSIST_MIN:-0.35}"
  STEP5_T1_LATENT_TRIGGER_BPS="${STEP5_T1_LATENT_TRIGGER_BPS:-15}"
  STEP5_T1_RESPECT_BIAS="${STEP5_T1_RESPECT_BIAS:-0}"

  STEP5_T2_BREAKOUT_RANGE_MAX_PCT="${STEP5_T2_BREAKOUT_RANGE_MAX_PCT:-0.35}"
  STEP5_T2_CONS_BARS="${STEP5_T2_CONS_BARS:-8}"
  STEP5_T2_ACCEPT_CLOSES="${STEP5_T2_ACCEPT_CLOSES:-1}"
  STEP5_T2_VOL_MULT="${STEP5_T2_VOL_MULT:-1.00}"
  STEP5_T2_VWAP_PIN_PCT="${STEP5_T2_VWAP_PIN_PCT:-0.008}"
  STEP5_T2_RANGE_MAX_PCT="${STEP5_T2_RANGE_MAX_PCT:-0.28}"
  STEP5_T2_VOL_BUILD_MULT="${STEP5_T2_VOL_BUILD_MULT:-1.00}"
  STEP5_T2_LATENT_VWAP_MIN="${STEP5_T2_LATENT_VWAP_MIN:-0.003}"
  STEP5_T2_LATENT_COMPRESSION_MIN="${STEP5_T2_LATENT_COMPRESSION_MIN:-6}"
  STEP5_T2_LATENT_VOLPERSIST_MIN="${STEP5_T2_LATENT_VOLPERSIST_MIN:-0.30}"
  STEP5_T2_LATENT_TRIGGER_BPS="${STEP5_T2_LATENT_TRIGGER_BPS:-10}"
  STEP5_T2_RESPECT_BIAS="${STEP5_T2_RESPECT_BIAS:-0}"
else
  if [ -z "$STEP1_RV_ATS_CAP" ]; then STEP1_RV_ATS_CAP=0.18; fi
  if [ -z "$STEP1_RV_ATS_MIN_HISTORY" ]; then STEP1_RV_ATS_MIN_HISTORY=6; fi
  if [ -z "$STEP1_RV_ATS_CONF_K" ]; then STEP1_RV_ATS_CONF_K=10; fi

  STEP2_T1_MIN_ADV_USD="${STEP2_T1_MIN_ADV_USD:-1000000}"
  STEP2_T1_MIN_ATR_PCT="${STEP2_T1_MIN_ATR_PCT:-0.015}"
  STEP2_T1_MAX_ATR_PCT="${STEP2_T1_MAX_ATR_PCT:-0.08}"
  STEP2_T1_MIN_VOL_PERSIST="${STEP2_T1_MIN_VOL_PERSIST:-0.55}"
  STEP2_T1_MIN_CAPABILITY="${STEP2_T1_MIN_CAPABILITY:-0.25}"

  STEP2_T2_MIN_ADV_USD="${STEP2_T2_MIN_ADV_USD:-750000}"
  STEP2_T2_MIN_ATR_PCT="${STEP2_T2_MIN_ATR_PCT:-0.02}"
  STEP2_T2_MAX_ATR_PCT="${STEP2_T2_MAX_ATR_PCT:-0.10}"
  STEP2_T2_MIN_VOL_PERSIST="${STEP2_T2_MIN_VOL_PERSIST:-0.50}"
  STEP2_T2_MIN_CAPABILITY="${STEP2_T2_MIN_CAPABILITY:-0.25}"

  STEP1_RV_MIN_PRICE_T1="${STEP1_RV_MIN_PRICE_T1:-2.0}"
  STEP1_RV_MIN_PRICE_T2="${STEP1_RV_MIN_PRICE_T2:-1.0}"
  STEP1_RV_MIN_ADV_USD_T1="${STEP1_RV_MIN_ADV_USD_T1:-2500000}"
  STEP1_RV_MIN_ADV_USD_T2="${STEP1_RV_MIN_ADV_USD_T2:-1000000}"
  STEP1_RV_MIN_ATR_PCT="${STEP1_RV_MIN_ATR_PCT:-0.012}"
  STEP1_RV_MAX_ATR_PCT="${STEP1_RV_MAX_ATR_PCT:-0.18}"
  STEP1_RV_MIN_MARKET_CAP="${STEP1_RV_MIN_MARKET_CAP:-0}"
  STEP1_RV_STRICT_MARKET_CAP="${STEP1_RV_STRICT_MARKET_CAP:-0}"

  STEP5_T1_BREAKOUT_RANGE_MAX_PCT="${STEP5_T1_BREAKOUT_RANGE_MAX_PCT:-0.15}"
  STEP5_T1_CONS_BARS="${STEP5_T1_CONS_BARS:-10}"
  STEP5_T1_ACCEPT_CLOSES="${STEP5_T1_ACCEPT_CLOSES:-2}"
  STEP5_T1_VOL_MULT="${STEP5_T1_VOL_MULT:-1.25}"
  STEP5_T1_VWAP_PIN_PCT="${STEP5_T1_VWAP_PIN_PCT:-0.003}"
  STEP5_T1_RANGE_MAX_PCT="${STEP5_T1_RANGE_MAX_PCT:-0.12}"
  STEP5_T1_VOL_BUILD_MULT="${STEP5_T1_VOL_BUILD_MULT:-1.05}"
  STEP5_T1_LATENT_VWAP_MIN="${STEP5_T1_LATENT_VWAP_MIN:-0.01}"
  STEP5_T1_LATENT_COMPRESSION_MIN="${STEP5_T1_LATENT_COMPRESSION_MIN:-20}"
  STEP5_T1_LATENT_VOLPERSIST_MIN="${STEP5_T1_LATENT_VOLPERSIST_MIN:-0.60}"
  STEP5_T1_LATENT_TRIGGER_BPS="${STEP5_T1_LATENT_TRIGGER_BPS:-20}"
  STEP5_T1_RESPECT_BIAS="${STEP5_T1_RESPECT_BIAS:-1}"

  STEP5_T2_BREAKOUT_RANGE_MAX_PCT="${STEP5_T2_BREAKOUT_RANGE_MAX_PCT:-0.22}"
  STEP5_T2_CONS_BARS="${STEP5_T2_CONS_BARS:-10}"
  STEP5_T2_ACCEPT_CLOSES="${STEP5_T2_ACCEPT_CLOSES:-2}"
  STEP5_T2_VOL_MULT="${STEP5_T2_VOL_MULT:-1.10}"
  STEP5_T2_VWAP_PIN_PCT="${STEP5_T2_VWAP_PIN_PCT:-0.005}"
  STEP5_T2_RANGE_MAX_PCT="${STEP5_T2_RANGE_MAX_PCT:-0.20}"
  STEP5_T2_VOL_BUILD_MULT="${STEP5_T2_VOL_BUILD_MULT:-1.05}"
  STEP5_T2_LATENT_VWAP_MIN="${STEP5_T2_LATENT_VWAP_MIN:-0.01}"
  STEP5_T2_LATENT_COMPRESSION_MIN="${STEP5_T2_LATENT_COMPRESSION_MIN:-10}"
  STEP5_T2_LATENT_VOLPERSIST_MIN="${STEP5_T2_LATENT_VOLPERSIST_MIN:-0.50}"
  STEP5_T2_LATENT_TRIGGER_BPS="${STEP5_T2_LATENT_TRIGGER_BPS:-15}"
  STEP5_T2_RESPECT_BIAS="${STEP5_T2_RESPECT_BIAS:-1}"
fi

if [ "$RV_LANE" = "fast" ]; then
  STEP1_SOURCE_ORDER="${STEP1_SOURCE_ORDER_FAST:-db,cache}"
  RV_OHLCV_SOURCE_ORDER="${RV_OHLCV_SOURCE_ORDER_FAST:-db,cache,vendor}"
  STEP1_RV_INTRADAY_SOURCE_ORDER="${STEP1_RV_INTRADAY_SOURCE_ORDER_FAST:-db,cache}"
  STEP1_RV_INTRADAY_LOOKBACK_DAYS="${STEP1_RV_INTRADAY_LOOKBACK_DAYS_FAST:-8}"
  STEP1_RV_INTRADAY_PREFILTER_TOP_N="${STEP1_RV_INTRADAY_PREFILTER_TOP_N_FAST:-900}"
  STEP1_RV_INTRADAY_PREFILTER_RELVOL_MIN="${STEP1_RV_INTRADAY_PREFILTER_RELVOL_MIN_FAST:-1.15}"
  STEP1_RV_INTRADAY_PREFILTER_ZVOL_MIN="${STEP1_RV_INTRADAY_PREFILTER_ZVOL_MIN_FAST:-0.40}"
  STEP1_RV_INTRADAY_PREFILTER_MIN_COVERAGE="${STEP1_RV_INTRADAY_PREFILTER_MIN_COVERAGE_FAST:-0.30}"
  STEP1_RV_INTRADAY_HARD_MIN_COVERAGE="${STEP1_RV_INTRADAY_HARD_MIN_COVERAGE_FAST:-0.00}"
  STEP1_RV_INTRADAY_LOW_COVERAGE_MODE="${STEP1_RV_INTRADAY_LOW_COVERAGE_MODE_FAST:-fallback_daily}"
  STEP1_RV_INTRADAY_RETRY_SOURCE_ORDER="${STEP1_RV_INTRADAY_RETRY_SOURCE_ORDER_FAST:-vendor,db,cache}"
  STEP1_RV_INTRADAY_RETRY_PROBE_TOP_N="${STEP1_RV_INTRADAY_RETRY_PROBE_TOP_N_FAST:-280}"
  STEP1_RV_MAX_UNIVERSE="${STEP1_RV_MAX_UNIVERSE_FAST:-2500}"
  STEP1_RV_MAX_CANDIDATES_T1="${STEP1_RV_MAX_CANDIDATES_T1_FAST:-120}"
  STEP1_RV_MAX_CANDIDATES_T2="${STEP1_RV_MAX_CANDIDATES_T2_FAST:-180}"
  STEP1_RV_WORKERS_T1="${STEP1_RV_WORKERS_T1_FAST:-8}"
  STEP1_RV_WORKERS_T2="${STEP1_RV_WORKERS_T2_FAST:-10}"
  LEGACY_STEP2_WORKERS_T1="${LEGACY_STEP2_WORKERS_T1_FAST:-8}"
  LEGACY_STEP2_WORKERS_T2="${LEGACY_STEP2_WORKERS_T2_FAST:-10}"
  LEGACY_STEP3_WORKERS_T1="${LEGACY_STEP3_WORKERS_T1_FAST:-8}"
  LEGACY_STEP3_WORKERS_T2="${LEGACY_STEP3_WORKERS_T2_FAST:-10}"
  LEGACY_STEP5_WORKERS_T1="${LEGACY_STEP5_WORKERS_T1_FAST:-6}"
  LEGACY_STEP5_WORKERS_T2="${LEGACY_STEP5_WORKERS_T2_FAST:-6}"
  LEGACY_STEP2_MAX_STALE_BDAYS="${LEGACY_STEP2_MAX_STALE_BDAYS_FAST:-1}"
fi

STEP1_DATE_ARGS=()
STEP2_DATE_ARGS=()
STEP3_DATE_ARGS=()
STEP4_DATE_ARGS=()
STEP5_DATE_ARGS=()
STEP7_DATE_ARGS=()
RUN_STAMP="$(date +%Y-%m-%d_%H%M%S)"
OUT_DIR="$ROOT_DIR/data/outputs"
TAPE_DIR="$ROOT_DIR/data/tape"
TAPE_RECORDER="$ROOT_DIR/../utilities/record_step_artifacts.py"
RUN_DATE="${RUN_ASOF_DATE:-$(date +%Y-%m-%d)}"
TIMINGS_LOG="$ROOT_DIR/logs/step_timings.log"
mkdir -p "$(dirname "$TIMINGS_LOG")"

STEP_TIMER_NAME=""
STEP_TIMER_TS=0
timing_step_start() {
  STEP_TIMER_NAME="$1"
  STEP_TIMER_TS="$(date +%s)"
  echo "[rv run_all] -> ${STEP_TIMER_NAME} started"
}

timing_step_end() {
  local end_ts elapsed
  end_ts="$(date +%s)"
  elapsed=$((end_ts - STEP_TIMER_TS))
  echo "[rv run_all] <- ${STEP_TIMER_NAME} done in ${elapsed}s"
  printf "%s|run=%s|asof=%s|lane=%s|step=%s|secs=%s\n" \
    "$(date '+%Y-%m-%d %H:%M:%S')" "$RUN_STAMP" "$RUN_DATE" "$RV_LANE" "$STEP_TIMER_NAME" "$elapsed" \
    >> "$TIMINGS_LOG"
}

finalize_archive() {
  if [ ! -d "${ARCHIVE_DIR:-}" ]; then
    echo "[legacy run_all] ERROR: Archive directory missing: ${ARCHIVE_DIR:-<unset>}" >&2
    exit 1
  fi
  if [ ! -x "$PY" ]; then
    echo "[legacy run_all] ERROR: Python not executable: $PY" >&2
    exit 1
  fi
  CONVERTER="$ROOT_DIR/../utilities/csv_to_parquet_converter.py"
  if [ ! -f "$CONVERTER" ]; then
    echo "[legacy run_all] ERROR: Converter not found: $CONVERTER" >&2
    exit 1
  fi

  if [ -z "$(find "$ARCHIVE_DIR" -type f -name "*.csv" -print -quit)" ]; then
    echo "[legacy run_all] No CSV files found in archive snapshot. Skipping conversion."
    return 0
  fi

  local attempt=1
  local max_attempts=3
  local rc=0
  while [ "$attempt" -le "$max_attempts" ]; do
    echo "[legacy run_all] Converting CSV to Parquet (attempt ${attempt}/${max_attempts})..."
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
      echo "[legacy run_all] ERROR: Parquet conversion failed after ${max_attempts} attempts." >&2
      exit "$rc"
    fi
    echo "[legacy run_all] WARN: Parquet conversion failed after ${max_attempts} attempts. Continuing." >&2
  fi
}

refresh_outputs_for_new_run() {
  mkdir -p "$OUT_DIR" "$TAPE_DIR"

  if [ "$RUN_ARCHIVE" = "1" ]; then
    ARCHIVE_DIR="$ROOT_DIR/data/archive/runs/${RUN_STAMP}"
    mkdir -p "$ARCHIVE_DIR/outputs"
    if [ -d "$OUT_DIR" ]; then
      cp -a "$OUT_DIR/." "$ARCHIVE_DIR/outputs/" || true
    fi
    finalize_archive
    echo "[legacy run_all] Archive complete: $ARCHIVE_DIR"
  fi

  # Keep manual subfolders; refresh active step artifacts in root outputs directory.
  find "$OUT_DIR" -maxdepth 1 -type f \( -name "step*.csv" -o -name "step*.json" -o -name "step*.parquet" \) -delete
}

refresh_outputs_for_new_run
if [ -n "$RUN_ASOF_DATE" ]; then
  STEP1_DATE_ARGS+=(--latest-week "$RUN_ASOF_DATE")
  STEP2_DATE_ARGS+=(--asof-date "$RUN_ASOF_DATE")
  STEP3_DATE_ARGS+=(--asof-date "$RUN_ASOF_DATE")
  STEP4_DATE_ARGS+=(--asof-date "$RUN_ASOF_DATE")
  STEP5_DATE_ARGS+=(--asof-date "$RUN_ASOF_DATE")
  STEP7_DATE_ARGS+=(--asof-date "$RUN_ASOF_DATE")
  echo "[legacy run_all] RUN_ASOF_DATE=$RUN_ASOF_DATE"
fi

TODAY_DATE="$(date +%Y-%m-%d)"
IS_HISTORICAL_RUN=0
if [ -n "$RUN_ASOF_DATE" ] && [[ "$RUN_ASOF_DATE" < "$TODAY_DATE" ]]; then
  IS_HISTORICAL_RUN=1
fi

if [ "$STEP1_HISTORICAL_REPLAY_MODE" = "1" ] && [ "$IS_HISTORICAL_RUN" = "1" ]; then
  # Historical replay should be deterministic: no live blend and no vendor drift.
  if [ -z "${STEP1_RV_FEATURE_SOURCE:-}" ]; then
    STEP1_RV_FEATURE_SOURCE="daily"
  fi
  STEP1_SOURCE_ORDER="$STEP1_SOURCE_ORDER_HIST"
  RV_OHLCV_SOURCE_ORDER="$RV_OHLCV_SOURCE_ORDER_HIST"
  if [ "$STEP1_USE_DB_UNIVERSE_ON_HIST" = "1" ]; then
    STEP1_UNIVERSE_FILE=""
  fi
  HIST_UNIVERSE_SOURCE="file"
  if [ -z "${STEP1_UNIVERSE_FILE:-}" ]; then
    HIST_UNIVERSE_SOURCE="db_fallback"
  fi
  echo "[rv run_all] historical replay mode active: feature_source=$STEP1_RV_FEATURE_SOURCE step1_source_order=$STEP1_SOURCE_ORDER ohlcv_source_order=$RV_OHLCV_SOURCE_ORDER universe_source=$HIST_UNIVERSE_SOURCE"
fi

echo "[rv run_all] lane=$RV_LANE profile=$RV_PROFILE source_order=$STEP1_SOURCE_ORDER intraday_source_order=$STEP1_RV_INTRADAY_SOURCE_ORDER retry_source_order=${STEP1_RV_INTRADAY_RETRY_SOURCE_ORDER:-none} max_universe=$STEP1_RV_MAX_UNIVERSE prefilter_top_n=$STEP1_RV_INTRADAY_PREFILTER_TOP_N hard_min_cov=$STEP1_RV_INTRADAY_HARD_MIN_COVERAGE low_cov_mode=$STEP1_RV_INTRADAY_LOW_COVERAGE_MODE"

# Default is cache->db->vendor for stale protection. You can still override via env.

record_tape() {
  local step="$1"
  local csv_path="${2:-}"
  local asof_date="${3:-$RUN_DATE}"
  if [ -z "$csv_path" ] || [ ! -f "$csv_path" ]; then
    return 0
  fi
  if [ ! -f "$TAPE_RECORDER" ]; then
    echo "[legacy run_all] WARN: tape recorder missing: $TAPE_RECORDER"
    return 0
  fi
  "$PY" "$TAPE_RECORDER" \
    --step "$step" \
    --csv "$csv_path" \
    --tape-root "$TAPE_DIR" \
    --asof-date "$asof_date" >/dev/null 2>&1 || echo "[legacy run_all] WARN: tape record failed for $step"
}

# Step 0: Optional FINRA ATS filesystem sync.
# Legacy pipeline now runs DB-first for Step1 ATS; download is fallback-only.
PIPELINE_START_TS="$(date +%s)"
echo "[rv run_all] -> pipeline_total started"
timing_step_start "step0"
if [ "$RUN_STEP0_DOWNLOAD" = "1" ]; then
  "$PY" "$ROOT_DIR/scripts/download_finra_ats_year.py" \
    --out-dir "$ROOT_DIR/data/ats_raw"
else
  echo "[legacy run_all] Step0 ATS download skipped (RUN_STEP0_DOWNLOAD=$RUN_STEP0_DOWNLOAD, DB-first mode)."
fi
timing_step_end

# Step 1: Candidate Universe (RV default, ATS optional fallback)
run_step1_for_tier() {
  local tier="$1"
  local mode
  local step1_feature_source
  mode="$(echo "$STEP1_MODE" | tr '[:lower:]' '[:upper:]')"
  if [ "$mode" = "ATS" ]; then
    local min_venues min_shares
    if [ "$tier" = "T1" ]; then
      min_venues=3
      min_shares=150000
    else
      min_venues=4
      min_shares=250000
    fi
    "$PY" "$ROOT_DIR/scripts/step1_ats_anomaly.py" \
      --ats-dir "$ROOT_DIR/data/ats_raw" \
      --out-dir "$ROOT_DIR/data/outputs" \
      --tier-mode "$tier" \
      --exclude-etf \
      --lookback 12 \
      --min-history 6 \
      --min-venues "$min_venues" \
      --min-weekly-shares "$min_shares" \
      --std-floor-abs 1000 \
      --std-floor-frac 0.15 \
      --venue-alpha 0.35 \
      ${STEP1_DATE_ARGS[@]+"${STEP1_DATE_ARGS[@]}"} \
      --verbose
    return
  fi

  if [ -n "${STEP1_RV_FEATURE_SOURCE}" ]; then
    step1_feature_source="$(echo "$STEP1_RV_FEATURE_SOURCE" | tr '[:upper:]' '[:lower:]')"
  elif [ "$mode" = "RV_LIVE" ]; then
    step1_feature_source="intraday"
  else
    step1_feature_source="daily"
  fi

  local max_candidates
  local workers
  local min_price
  local min_adv_usd
  local STEP1_MANUAL_ARGS=()
  local STEP1_UNIVERSE_ARGS=()
  if [ "$tier" = "T1" ]; then
    max_candidates="$STEP1_RV_MAX_CANDIDATES_T1"
    workers="$STEP1_RV_WORKERS_T1"
    min_price="$STEP1_RV_MIN_PRICE_T1"
    min_adv_usd="$STEP1_RV_MIN_ADV_USD_T1"
  else
    max_candidates="$STEP1_RV_MAX_CANDIDATES_T2"
    workers="$STEP1_RV_WORKERS_T2"
    min_price="$STEP1_RV_MIN_PRICE_T2"
    min_adv_usd="$STEP1_RV_MIN_ADV_USD_T2"
  fi
  if [ -n "${STEP1_MANUAL_TICKERS_FILE:-}" ]; then
    STEP1_MANUAL_ARGS=(--manual-tickers-file "$STEP1_MANUAL_TICKERS_FILE")
  fi
  if [ -n "${STEP1_UNIVERSE_FILE:-}" ] && [ -f "$STEP1_UNIVERSE_FILE" ]; then
    STEP1_UNIVERSE_ARGS=(--universe-file "$STEP1_UNIVERSE_FILE")
  fi

  QM_WORKERS="$workers" \
  QM_INTRADAY_SOURCE_ORDER="$STEP1_RV_INTRADAY_SOURCE_ORDER" \
  QM_INTRADAY_PROVIDERS="$STEP1_RV_INTRADAY_PROVIDERS" \
  QM_OHLCV_DAILY_CACHE_DIR="$STEP1_RV_CACHE_DIR" "$PY" "$ROOT_DIR/scripts/step1_live_flow.py" \
    --out-dir "$ROOT_DIR/data/outputs" \
    --tier-mode "$tier" \
    ${STEP1_UNIVERSE_ARGS[@]+"${STEP1_UNIVERSE_ARGS[@]}"} \
    ${STEP1_MANUAL_ARGS[@]+"${STEP1_MANUAL_ARGS[@]}"} \
    --source-order "$STEP1_SOURCE_ORDER" \
    --feature-source "$step1_feature_source" \
    --intraday-lookback-days "$STEP1_RV_INTRADAY_LOOKBACK_DAYS" \
    --intraday-interval "$STEP1_RV_INTRADAY_INTERVAL" \
    --intraday-prefilter-top-n "$STEP1_RV_INTRADAY_PREFILTER_TOP_N" \
    --intraday-prefilter-relvol-min "$STEP1_RV_INTRADAY_PREFILTER_RELVOL_MIN" \
    --intraday-prefilter-zvol-min "$STEP1_RV_INTRADAY_PREFILTER_ZVOL_MIN" \
    --intraday-prefilter-min-coverage "$STEP1_RV_INTRADAY_PREFILTER_MIN_COVERAGE" \
    --intraday-hard-min-coverage "$STEP1_RV_INTRADAY_HARD_MIN_COVERAGE" \
    --intraday-low-coverage-mode "$STEP1_RV_INTRADAY_LOW_COVERAGE_MODE" \
    --intraday-retry-source-order "$STEP1_RV_INTRADAY_RETRY_SOURCE_ORDER" \
    --intraday-retry-probe-top-n "$STEP1_RV_INTRADAY_RETRY_PROBE_TOP_N" \
    --provider alphavantage \
    --max-universe "$STEP1_RV_MAX_UNIVERSE" \
    --max-candidates "$max_candidates" \
    --min-price "$min_price" \
    --min-adv-usd "$min_adv_usd" \
    --min-market-cap "$STEP1_RV_MIN_MARKET_CAP" \
    --strict-market-cap "$STEP1_RV_STRICT_MARKET_CAP" \
    --min-atr-pct "$STEP1_RV_MIN_ATR_PCT" \
    --max-atr-pct "$STEP1_RV_MAX_ATR_PCT" \
    --max-stale-bdays "$STEP1_RV_MAX_STALE_BDAYS" \
    --ats-mode "$STEP1_RV_ATS_MODE" \
    --ats-cap "$STEP1_RV_ATS_CAP" \
    --ats-min-history "$STEP1_RV_ATS_MIN_HISTORY" \
    --ats-conf-k "$STEP1_RV_ATS_CONF_K" \
    --workers "$workers" \
    --include-watch "$STEP1_RV_INCLUDE_WATCH" \
    ${STEP1_DATE_ARGS[@]+"${STEP1_DATE_ARGS[@]}"} \
    --verbose
}

csv_data_rows() {
  local path="$1"
  if [ -z "$path" ] || [ ! -f "$path" ]; then
    echo 0
    return 0
  fi
  local n
  n="$(wc -l < "$path" 2>/dev/null || echo 0)"
  if [ "${n:-0}" -le 1 ]; then
    echo 0
  else
    echo $((n - 1))
  fi
}

timing_step_start "step1"
run_step1_for_tier T1

# Capture latest T1 output from Step 1
STEP1_T1="$(ls -1t "$ROOT_DIR/data/outputs"/step1_candidates_*_T1.csv 2>/dev/null | head -n 1)"
if [ -z "${STEP1_T1}" ]; then
  echo "ERROR: Step 1 T1 output not found in $ROOT_DIR/data/outputs"
  exit 1
fi

run_step1_for_tier T2

# Capture latest T2 output from Step 1
STEP1_T2="$(ls -1t "$ROOT_DIR/data/outputs"/step1_candidates_*_T2.csv 2>/dev/null | head -n 1)"
if [ -z "${STEP1_T2}" ]; then
  echo "ERROR: Step 1 T2 output not found in $ROOT_DIR/data/outputs"
  exit 1
fi
if [ "$STEP1_ENFORCE_DISJOINT_TIERS" = "1" ]; then
  "$PY" "$ROOT_DIR/scripts/step1_tier_residualize.py" \
    --t1-csv "$STEP1_T1" \
    --t2-csv "$STEP1_T2" \
    --out-csv "$STEP1_T2" \
    --min-rows "$STEP1_T2_MIN_ROWS_AFTER_RESIDUAL" \
    --verbose
fi
STEP1_T1_ROWS="$(csv_data_rows "$STEP1_T1")"
STEP1_T2_ROWS="$(csv_data_rows "$STEP1_T2")"
echo "[rv run_all] Step1 output rows: T1=$STEP1_T1_ROWS T2=$STEP1_T2_ROWS"

if [ "$RV_ABORT_ON_EMPTY_STEP1" = "1" ] && [ "$STEP1_T1_ROWS" -eq 0 ] && [ "$STEP1_T2_ROWS" -eq 0 ]; then
  ALERT_DIR="$ROOT_DIR/data/live/alerts"
  mkdir -p "$ALERT_DIR"
  ALERT_FILE="$ALERT_DIR/rv_step1_empty_$(date +%Y%m%d_%H%M%S).txt"
  {
    echo "ts=$(date '+%Y-%m-%d %H:%M:%S')"
    echo "run_date=$RUN_DATE"
    echo "lane=$RV_LANE"
    echo "reason=step1_empty_both_tiers"
    echo "t1_rows=$STEP1_T1_ROWS"
    echo "t2_rows=$STEP1_T2_ROWS"
  } > "$ALERT_FILE"
  cp "$ALERT_FILE" "$ALERT_DIR/rv_step1_empty_latest.txt" 2>/dev/null || true
  if [ "$RUN_STEP7_CORE_EMAIL" = "1" ]; then
    REPORT_ASOF="${RUN_ASOF_DATE:-$(date +%Y-%m-%d)}"
    "$PY" "$ROOT_DIR/../utilities/generate_honeydew_legacy_core_orders_report.py" \
      --out-dir "$ROOT_DIR/data/outputs" \
      --asof-date "$REPORT_ASOF" \
      --email-theme rv \
      --report-label "$LEGACY_CORE_REPORT_LABEL" \
      --verbose || echo "[legacy run_all] WARN: zero-row RV report email failed"
  fi
  echo "[rv run_all] ERROR: Step1 produced zero candidates in both tiers (see $ALERT_FILE). Aborting."
  exit 12
fi

record_tape "step01_candidates_T1" "$STEP1_T1" "$RUN_DATE"
record_tape "step01_history_T1" "$ROOT_DIR/data/outputs/step1_weekly_agg_history_T1.csv" "$RUN_DATE"
record_tape "step01_candidates_T2" "$STEP1_T2" "$RUN_DATE"
record_tape "step01_history_T2" "$ROOT_DIR/data/outputs/step1_weekly_agg_history_T2.csv" "$RUN_DATE"
timing_step_end

# Step 2: Liquidity Filter (T1 then T2)
timing_step_start "step2"
"$PY" "$ROOT_DIR/scripts/step2_liquidity_vol.py" \
  --in-csv "$STEP1_T1" \
  --out-dir "$ROOT_DIR/data/outputs" \
  --source alphavantage \
  --source-order "$RV_OHLCV_SOURCE_ORDER" \
  --lookback-days 260 \
  --cache-dir "$LEGACY_OHLCV_CACHE_DIR" \
  --max-cache-age-days 1 \
  --refresh-buffer-bdays 10 \
  --workers "$LEGACY_STEP2_WORKERS_T1" \
  --max-stale-bdays "$LEGACY_STEP2_MAX_STALE_BDAYS" \
  --dump-ohlcv-raw "$LEGACY_STEP2_DUMP_RAW" \
  --pause-sec "$LEGACY_STEP2_PAUSE_SEC" \
  --min-adv-usd "$STEP2_T1_MIN_ADV_USD" \
  --min-atr-pct "$STEP2_T1_MIN_ATR_PCT" \
  --max-atr-pct "$STEP2_T1_MAX_ATR_PCT" \
  --min-vol-persist "$STEP2_T1_MIN_VOL_PERSIST" \
  --min-capability "$STEP2_T1_MIN_CAPABILITY" \
  ${STEP2_DATE_ARGS[@]+"${STEP2_DATE_ARGS[@]}"} \
  --verbose

"$PY" "$ROOT_DIR/scripts/step2_liquidity_vol.py" \
  --in-csv "$STEP1_T2" \
  --out-dir "$ROOT_DIR/data/outputs" \
  --source alphavantage \
  --source-order "$RV_OHLCV_SOURCE_ORDER" \
  --lookback-days 260 \
  --cache-dir "$LEGACY_OHLCV_CACHE_DIR" \
  --max-cache-age-days 1 \
  --refresh-buffer-bdays 10 \
  --workers "$LEGACY_STEP2_WORKERS_T2" \
  --max-stale-bdays "$LEGACY_STEP2_MAX_STALE_BDAYS" \
  --dump-ohlcv-raw "$LEGACY_STEP2_DUMP_RAW" \
  --pause-sec "$LEGACY_STEP2_PAUSE_SEC" \
  --min-adv-usd "$STEP2_T2_MIN_ADV_USD" \
  --min-atr-pct "$STEP2_T2_MIN_ATR_PCT" \
  --max-atr-pct "$STEP2_T2_MAX_ATR_PCT" \
  --min-vol-persist "$STEP2_T2_MIN_VOL_PERSIST" \
  --min-capability "$STEP2_T2_MIN_CAPABILITY" \
  ${STEP2_DATE_ARGS[@]+"${STEP2_DATE_ARGS[@]}"} \
  --verbose

# Capture latest T1/T2 outputs from Step 2
STEP2_T1="$(ls -1t "$ROOT_DIR/data/outputs"/step2_tradable_*_T1.csv 2>/dev/null | head -n 1)"
if [ -z "${STEP2_T1}" ]; then
  echo "ERROR: Step 2 T1 output not found in $ROOT_DIR/data/outputs"
  exit 1
fi

STEP2_T2="$(ls -1t "$ROOT_DIR/data/outputs"/step2_tradable_*_T2.csv 2>/dev/null | head -n 1)"
if [ -z "${STEP2_T2}" ]; then
  echo "ERROR: Step 2 T2 output not found in $ROOT_DIR/data/outputs"
  exit 1
fi
record_tape "step02_T1" "$STEP2_T1" "$RUN_DATE"
record_tape "step02_T2" "$STEP2_T2" "$RUN_DATE"
timing_step_end

# Step 3: VWAP Behavior (T1 then T2)
timing_step_start "step3"
"$PY" "$ROOT_DIR/scripts/step3_vwap_behavior.py" \
  --in-csv "$STEP2_T1" \
  --out-dir "$ROOT_DIR/data/outputs" \
  --source alphavantage \
  --source-order "$RV_OHLCV_SOURCE_ORDER" \
  --lookback-days 260 \
  --cache-dir "$LEGACY_OHLCV_CACHE_DIR" \
  --cache-fresh-days 1 \
  --refresh-buffer-bdays 3 \
  --rank-mode lanes \
  --workers "$LEGACY_STEP3_WORKERS_T1" \
  --min-travel-60d 0.20 \
  --min-vol-persist 0.40 \
  --pause-sec "$LEGACY_STEP3_PAUSE_SEC" \
  --anchor latest \
  ${STEP3_DATE_ARGS[@]+"${STEP3_DATE_ARGS[@]}"} \
  --verbose \
  --show-top 25

"$PY" "$ROOT_DIR/scripts/step3_vwap_behavior.py" \
  --in-csv "$STEP2_T2" \
  --out-dir "$ROOT_DIR/data/outputs" \
  --source alphavantage \
  --source-order "$RV_OHLCV_SOURCE_ORDER" \
  --lookback-days 260 \
  --cache-dir "$LEGACY_OHLCV_CACHE_DIR" \
  --cache-fresh-days 1 \
  --refresh-buffer-bdays 3 \
  --rank-mode lanes \
  --workers "$LEGACY_STEP3_WORKERS_T2" \
  --min-travel-60d 0.15 \
  --min-vol-persist 0.30 \
  --pause-sec "$LEGACY_STEP3_PAUSE_SEC" \
  --anchor latest \
  ${STEP3_DATE_ARGS[@]+"${STEP3_DATE_ARGS[@]}"} \
  --verbose \
  --show-top 25

# Capture deterministic Step 3 primary outputs (avoid lane sidecars like ranked_latent/mid/expanded)
STEP2_T1_STEM="$(basename "${STEP2_T1%.csv}")"
STEP2_T2_STEM="$(basename "${STEP2_T2%.csv}")"
STEP3_T1="$ROOT_DIR/data/outputs/step3_ranked_${STEP2_T1_STEM}.csv"
STEP3_T2="$ROOT_DIR/data/outputs/step3_ranked_${STEP2_T2_STEM}.csv"
if [ ! -f "$STEP3_T1" ]; then
  echo "ERROR: Step 3 T1 primary output not found: $STEP3_T1"
  exit 1
fi
if [ ! -f "$STEP3_T2" ]; then
  echo "ERROR: Step 3 T2 primary output not found: $STEP3_T2"
  exit 1
fi
echo "[legacy run_all] STEP3_T1=$STEP3_T1"
echo "[legacy run_all] STEP3_T2=$STEP3_T2"
record_tape "step03_T1" "$STEP3_T1" "$RUN_DATE"
record_tape "step03_T2" "$STEP3_T2" "$RUN_DATE"
timing_step_end

# Step 4: Market Regime (shared)
timing_step_start "step4"
"$PY" "$ROOT_DIR/scripts/step4_market_regime.py" \
  --out-dir "$ROOT_DIR/data/outputs" \
  --source "$STEP4_SOURCE" \
  --source-order "$RV_OHLCV_SOURCE_ORDER" \
  --cache-dir "$LEGACY_MARKET_RAW_CACHE_DIR" \
  --cache-fresh-bdays 0 \
  ${STEP4_DATE_ARGS[@]+"${STEP4_DATE_ARGS[@]}"} \
  --verbose

STEP4_CSV="$(ls -1t "$ROOT_DIR/data/outputs"/step4_market_regime_*.csv 2>/dev/null | head -n 1)"
if [ -z "${STEP4_CSV}" ]; then
  echo "ERROR: Step 4 market regime output not found in $ROOT_DIR/data/outputs"
  exit 1
fi
record_tape "step04" "$STEP4_CSV" "$RUN_DATE"
timing_step_end

# Step 5: Entry Trigger (T1 then T2)
timing_step_start "step5"
"$PY" "$ROOT_DIR/scripts/step5_entry_trigger.py" \
  --in-csv "$STEP3_T1" \
  --out-dir "$ROOT_DIR/data/outputs" \
  --source-order "$RV_OHLCV_SOURCE_ORDER" \
  --scan-days 1 \
  --lookback-days 365 \
  --cons-bars "$STEP5_T1_CONS_BARS" \
  --buffer-pct 0.001 \
  --buffer-atr-mult 0.5 \
  --buffer-cap-pct 0.02 \
  --breakout-range-max-pct "$STEP5_T1_BREAKOUT_RANGE_MAX_PCT" \
  --accept-closes "$STEP5_T1_ACCEPT_CLOSES" \
  --vol-ma 20 \
  --vol-mult "$STEP5_T1_VOL_MULT" \
  --vwap-pin-pct "$STEP5_T1_VWAP_PIN_PCT" \
  --range-max-pct "$STEP5_T1_RANGE_MAX_PCT" \
  --edge-pct 0.02 \
  --vol-build-mult "$STEP5_T1_VOL_BUILD_MULT" \
  --latent-vwap-min "$STEP5_T1_LATENT_VWAP_MIN" \
  --latent-compression-min "$STEP5_T1_LATENT_COMPRESSION_MIN" \
  --latent-volpersist-min "$STEP5_T1_LATENT_VOLPERSIST_MIN" \
  --latent-absorption-min 0 \
  --latent-trigger-bps "$STEP5_T1_LATENT_TRIGGER_BPS" \
  --respect-behavior-bias "$STEP5_T1_RESPECT_BIAS" \
  --max-anomaly-age-bdays 25 \
  --anomaly-anchor-pre-bdays 5 \
  --anomaly-anchor-post-bdays 25 \
  --workers "$LEGACY_STEP5_WORKERS_T1" \
  --pause-sec "$LEGACY_STEP5_PAUSE_SEC" \
  ${STEP5_DATE_ARGS[@]+"${STEP5_DATE_ARGS[@]}"} \
  --cache-dir "$LEGACY_OHLCV_CACHE_DIR" \
  --verbose \
  --show-top 50 \
  --enable-watchlist \
  --skip-5b

"$PY" "$ROOT_DIR/scripts/step5_entry_trigger.py" \
  --in-csv "$STEP3_T2" \
  --out-dir "$ROOT_DIR/data/outputs" \
  --source-order "$RV_OHLCV_SOURCE_ORDER" \
  --scan-days 1 \
  --lookback-days 365 \
  --cons-bars "$STEP5_T2_CONS_BARS" \
  --buffer-pct 0.001 \
  --buffer-atr-mult 0.5 \
  --buffer-cap-pct 0.02 \
  --breakout-range-max-pct "$STEP5_T2_BREAKOUT_RANGE_MAX_PCT" \
  --accept-closes "$STEP5_T2_ACCEPT_CLOSES" \
  --vol-ma 20 \
  --vol-mult "$STEP5_T2_VOL_MULT" \
  --vwap-pin-pct "$STEP5_T2_VWAP_PIN_PCT" \
  --range-max-pct "$STEP5_T2_RANGE_MAX_PCT" \
  --edge-pct 0.02 \
  --vol-build-mult "$STEP5_T2_VOL_BUILD_MULT" \
  --latent-vwap-min "$STEP5_T2_LATENT_VWAP_MIN" \
  --latent-compression-min "$STEP5_T2_LATENT_COMPRESSION_MIN" \
  --latent-volpersist-min "$STEP5_T2_LATENT_VOLPERSIST_MIN" \
  --latent-absorption-min 0 \
  --latent-trigger-bps "$STEP5_T2_LATENT_TRIGGER_BPS" \
  --respect-behavior-bias "$STEP5_T2_RESPECT_BIAS" \
  --max-anomaly-age-bdays 25 \
  --anomaly-anchor-pre-bdays 5 \
  --anomaly-anchor-post-bdays 25 \
  --workers "$LEGACY_STEP5_WORKERS_T2" \
  --pause-sec "$LEGACY_STEP5_PAUSE_SEC" \
  ${STEP5_DATE_ARGS[@]+"${STEP5_DATE_ARGS[@]}"} \
  --cache-dir "$LEGACY_OHLCV_CACHE_DIR" \
  --verbose \
  --show-top 50 \
  --skip-5b

# Capture deterministic Step 5 primary outputs from Step3 stems
STEP3_T1_STEM="$(basename "${STEP3_T1%.csv}")"
STEP3_T2_STEM="$(basename "${STEP3_T2%.csv}")"
STEP5_T1="$ROOT_DIR/data/outputs/step5_entry_${STEP3_T1_STEM}.csv"
STEP5_T2="$ROOT_DIR/data/outputs/step5_entry_${STEP3_T2_STEM}.csv"
if [ ! -f "$STEP5_T1" ]; then
  echo "ERROR: Step 5 T1 primary output not found: $STEP5_T1"
  exit 1
fi
if [ ! -f "$STEP5_T2" ]; then
  echo "ERROR: Step 5 T2 primary output not found: $STEP5_T2"
  exit 1
fi
echo "[legacy run_all] STEP5_T1=$STEP5_T1"
echo "[legacy run_all] STEP5_T2=$STEP5_T2"
record_tape "step05_T1" "$STEP5_T1" "$RUN_DATE"
record_tape "step05_T2" "$STEP5_T2" "$RUN_DATE"
timing_step_end

if [ "$RUN_STEP7" = "1" ]; then
  timing_step_start "step7"
  # Non-interactive default; override by exporting STEP7_EQUITY.
  STEP7_EQUITY="${STEP7_EQUITY:-10000}"

  # Step 7: Rank Allocator (T1 then T2)
  "$PY" "$ROOT_DIR/scripts/step7_rank_allocator.py" \
    --in-csv "$STEP5_T1" \
    --out-dir "$ROOT_DIR/data/outputs" \
    --equity "$STEP7_EQUITY" \
    --risk-pct 0.01 \
    --side BOTH \
    --comparison-mode \
    --rank-model watch_qr_timing \
    --rank-vol-boost 0.10 \
    --rank-w-squeeze "$STEP7_RANK_W_SQUEEZE" \
    --squeeze-turnover-cap "$STEP7_SQUEEZE_TURNOVER_CAP" \
    --squeeze-min-dollar-vol "$STEP7_SQUEEZE_MIN_DOLLAR_VOL" \
    --squeeze-max-atr-pct "$STEP7_SQUEEZE_MAX_ATR_PCT" \
    --watch-tail-if-no-entry "$STEP7_WATCH_TAIL_IF_NO_ENTRY" \
    --max-long-signals 5 \
    --max-short-signals 5 \
    --no-step7b \
    ${STEP7_DATE_ARGS[@]+"${STEP7_DATE_ARGS[@]}"} \
    --regime-csv "$STEP4_CSV" \
    --verbose

  "$PY" "$ROOT_DIR/scripts/step7_rank_allocator.py" \
    --in-csv "$STEP5_T2" \
    --out-dir "$ROOT_DIR/data/outputs" \
    --equity "$STEP7_EQUITY" \
    --risk-pct 0.01 \
    --side BOTH \
    --comparison-mode \
    --rank-model watch_qr_timing \
    --rank-vol-boost 0.10 \
    --rank-w-squeeze "$STEP7_RANK_W_SQUEEZE" \
    --squeeze-turnover-cap "$STEP7_SQUEEZE_TURNOVER_CAP" \
    --squeeze-min-dollar-vol "$STEP7_SQUEEZE_MIN_DOLLAR_VOL" \
    --squeeze-max-atr-pct "$STEP7_SQUEEZE_MAX_ATR_PCT" \
    --watch-tail-if-no-entry "$STEP7_WATCH_TAIL_IF_NO_ENTRY" \
    --max-long-signals 5 \
    --max-short-signals 5 \
    --no-step7b \
    ${STEP7_DATE_ARGS[@]+"${STEP7_DATE_ARGS[@]}"} \
    --regime-csv "$STEP4_CSV" \
    --verbose

  if [ "$RUN_STEP7_CORE_EMAIL" = "1" ]; then
    REPORT_ASOF="${RUN_ASOF_DATE:-$(date +%Y-%m-%d)}"
    "$PY" "$ROOT_DIR/../utilities/generate_honeydew_legacy_core_orders_report.py" \
      --out-dir "$ROOT_DIR/data/outputs" \
      --asof-date "$REPORT_ASOF" \
      --email-theme rv \
      --report-label "$LEGACY_CORE_REPORT_LABEL" \
      --verbose || echo "[legacy run_all] WARN: legacy core orders email failed"
  fi
  timing_step_end
else
  echo "[legacy run_all] Step7 disabled via RUN_STEP7=0"
fi

if [ "$RUN_STEP7C_INTRADAY" = "1" ]; then
  timing_step_start "step7c"
  STEP7C_ARGS=()
  if [ "$LEGACY_STEP7C_CACHE_ONLY" = "1" ]; then
    STEP7C_ARGS+=(--cache-only)
  fi
  if [ -n "$RUN_ASOF_DATE" ]; then
    STEP7C_ARGS+=(--asof-ts "$RUN_ASOF_DATE 16:00:00")
  fi

  "$PY" "$ROOT_DIR/scripts/step7c_intraday_engine_fast.py" \
    --orders-dir "$ROOT_DIR/data/outputs" \
    --live-dir "$ROOT_DIR/data/live/step7c" \
    --cache-dir "$ROOT_DIR/data/live/step7c/cache/intraday" \
    --workers "$LEGACY_STEP7C_WORKERS" \
    --retain-days "$LEGACY_STEP7C_RETAIN_DAYS" \
    --rolling-days "$LEGACY_STEP7C_ROLLING_DAYS" \
    --stale-minutes-5m "$LEGACY_STEP7C_STALE_MIN_5M" \
    --stale-minutes-15m "$LEGACY_STEP7C_STALE_MIN_15M" \
    --market-max-age-minutes "$LEGACY_STEP7C_MARK_MAX_AGE" \
    --max-watch "$LEGACY_STEP7C_MAX_WATCH" \
    ${STEP7C_ARGS[@]+"${STEP7C_ARGS[@]}"} \
    --verbose
  timing_step_end
else
  echo "[legacy run_all] Step7c intraday disabled via RUN_STEP7C_INTRADAY=0"
fi
PIPELINE_END_TS="$(date +%s)"
PIPELINE_SECS=$((PIPELINE_END_TS - PIPELINE_START_TS))
echo "[rv run_all] <- pipeline_total done in ${PIPELINE_SECS}s"
printf "%s|run=%s|asof=%s|lane=%s|step=%s|secs=%s\n" \
  "$(date '+%Y-%m-%d %H:%M:%S')" "$RUN_STAMP" "$RUN_DATE" "$RV_LANE" "pipeline_total" "$PIPELINE_SECS" \
  >> "$TIMINGS_LOG"
