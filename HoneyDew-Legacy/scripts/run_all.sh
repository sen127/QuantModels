#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="${PYTHON_BIN:-/usr/local/bin/python3}"

# Prevent overlapping legacy runs from trampling outputs / duplicate emails.
LOCK_DIR="$ROOT_DIR/data/live/.legacy_run_lock"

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
    echo "[legacy run_all] Another legacy run is active (pid=$prior_pid). Skipping this invocation."
    exit 0
  fi

  echo "[legacy run_all] Stale lock detected at $LOCK_DIR; recovering."
  rm -rf "$LOCK_DIR" 2>/dev/null || true
  if mkdir "$LOCK_DIR" 2>/dev/null; then
    echo "$$" > "$LOCK_DIR/pid"
    date '+%Y-%m-%d %H:%M:%S' > "$LOCK_DIR/started_at"
    return 0
  fi
  echo "[legacy run_all] ERROR: unable to acquire run lock at $LOCK_DIR"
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
export QM_OHLCV_DAILY_CACHE_DIR="${QM_OHLCV_DAILY_CACHE_DIR:-$ROOT_DIR/data/cache/ohlcv}"
RUN_STEP0_DOWNLOAD="${RUN_STEP0_DOWNLOAD:-0}"
RUN_ASOF_DATE="${RUN_ASOF_DATE:-}"
RUN_STEP7="${RUN_STEP7:-1}"
RUN_STEP7_CORE_EMAIL="${RUN_STEP7_CORE_EMAIL:-1}"
RUN_STEP7C_INTRADAY="${RUN_STEP7C_INTRADAY:-0}"
RUN_ARCHIVE="${RUN_ARCHIVE:-0}"              # 1=archive outputs snapshot before refresh
RUN_ARCHIVE_STRICT="${RUN_ARCHIVE_STRICT:-0}" # 1=fail run if archive parquet conversion fails
LEGACY_CORE_REPORT_LABEL="${LEGACY_CORE_REPORT_LABEL:-HoneyDew Legacy Core}"
LEGACY_STEP2_WORKERS_T1="${LEGACY_STEP2_WORKERS_T1:-6}"
LEGACY_STEP2_WORKERS_T2="${LEGACY_STEP2_WORKERS_T2:-8}"
LEGACY_STEP2_PAUSE_SEC="${LEGACY_STEP2_PAUSE_SEC:-0.0}"
LEGACY_STEP2_DUMP_RAW="${LEGACY_STEP2_DUMP_RAW:-0}"
LEGACY_STEP7C_WORKERS="${LEGACY_STEP7C_WORKERS:-3}"
LEGACY_STEP7C_RETAIN_DAYS="${LEGACY_STEP7C_RETAIN_DAYS:-30}"
LEGACY_STEP7C_ROLLING_DAYS="${LEGACY_STEP7C_ROLLING_DAYS:-2}"
LEGACY_STEP7C_STALE_MIN_5M="${LEGACY_STEP7C_STALE_MIN_5M:-10}"
LEGACY_STEP7C_STALE_MIN_15M="${LEGACY_STEP7C_STALE_MIN_15M:-20}"
LEGACY_STEP7C_MARK_MAX_AGE="${LEGACY_STEP7C_MARK_MAX_AGE:-15}"
LEGACY_STEP7C_MAX_WATCH="${LEGACY_STEP7C_MAX_WATCH:-20}"
LEGACY_STEP7C_CACHE_ONLY="${LEGACY_STEP7C_CACHE_ONLY:-0}"

STEP1_DATE_ARGS=()
STEP2_DATE_ARGS=()
STEP3_DATE_ARGS=()
STEP4_DATE_ARGS=()
STEP5_DATE_ARGS=()
STEP7_DATE_ARGS=()
RUN_STAMP="$(date +%Y-%m-%d_%H%M%S)"
OUT_DIR="$ROOT_DIR/data/outputs"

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
  mkdir -p "$OUT_DIR"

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

# Step 0: Optional FINRA ATS filesystem sync.
# Legacy pipeline now runs DB-first for Step1 ATS; download is fallback-only.
if [ "$RUN_STEP0_DOWNLOAD" = "1" ]; then
  "$PY" "$ROOT_DIR/scripts/download_finra_ats_year.py" \
    --out-dir "$ROOT_DIR/data/ats_raw"
else
  echo "[legacy run_all] Step0 ATS download skipped (RUN_STEP0_DOWNLOAD=$RUN_STEP0_DOWNLOAD, DB-first mode)."
fi

# Step 1: ATS Anomaly (T1 then T2)
"$PY" "$ROOT_DIR/scripts/step1_ats_anomaly.py" \
  --ats-dir "$ROOT_DIR/data/ats_raw" \
  --out-dir "$ROOT_DIR/data/outputs" \
  --tier-mode T1 \
  --exclude-etf \
  --lookback 12 \
  --min-history 6 \
  --min-venues 3 \
  --min-weekly-shares 150000 \
  --std-floor-abs 1000 \
  --std-floor-frac 0.15 \
  --venue-alpha 0.35 \
  ${STEP1_DATE_ARGS[@]+"${STEP1_DATE_ARGS[@]}"} \
  --verbose

# Capture latest T1 output from Step 1
STEP1_T1="$(ls -1t "$ROOT_DIR/data/outputs"/step1_candidates_*_T1.csv 2>/dev/null | head -n 1)"
if [ -z "${STEP1_T1}" ]; then
  echo "ERROR: Step 1 T1 output not found in $ROOT_DIR/data/outputs"
  exit 1
fi

"$PY" "$ROOT_DIR/scripts/step1_ats_anomaly.py" \
  --ats-dir "$ROOT_DIR/data/ats_raw" \
  --out-dir "$ROOT_DIR/data/outputs" \
  --tier-mode T2 \
  --exclude-etf \
  --lookback 12 \
  --min-history 6 \
  --min-venues 4 \
  --min-weekly-shares 250000 \
  --std-floor-abs 1000 \
  --std-floor-frac 0.15 \
  --venue-alpha 0.35 \
  ${STEP1_DATE_ARGS[@]+"${STEP1_DATE_ARGS[@]}"} \
  --verbose

# Capture latest T2 output from Step 1
STEP1_T2="$(ls -1t "$ROOT_DIR/data/outputs"/step1_candidates_*_T2.csv 2>/dev/null | head -n 1)"
if [ -z "${STEP1_T2}" ]; then
  echo "ERROR: Step 1 T2 output not found in $ROOT_DIR/data/outputs"
  exit 1
fi

# Step 2: Liquidity Filter (T1 then T2)
"$PY" "$ROOT_DIR/scripts/step2_liquidity_vol.py" \
  --in-csv "$STEP1_T1" \
  --out-dir "$ROOT_DIR/data/outputs" \
  --source alphavantage \
  --lookback-days 260 \
  --cache-dir "$ROOT_DIR/data/cache/ohlcv" \
  --max-cache-age-days 1 \
  --refresh-buffer-bdays 10 \
  --workers "$LEGACY_STEP2_WORKERS_T1" \
  --dump-ohlcv-raw "$LEGACY_STEP2_DUMP_RAW" \
  --pause-sec "$LEGACY_STEP2_PAUSE_SEC" \
  --min-adv-usd 1000000 \
  --min-atr-pct 0.015 \
  --max-atr-pct 0.08 \
  --min-vol-persist 0.55 \
  --min-capability 0.25 \
  ${STEP2_DATE_ARGS[@]+"${STEP2_DATE_ARGS[@]}"} \
  --verbose

"$PY" "$ROOT_DIR/scripts/step2_liquidity_vol.py" \
  --in-csv "$STEP1_T2" \
  --out-dir "$ROOT_DIR/data/outputs" \
  --source alphavantage \
  --lookback-days 260 \
  --cache-dir "$ROOT_DIR/data/cache/ohlcv" \
  --max-cache-age-days 1 \
  --refresh-buffer-bdays 10 \
  --workers "$LEGACY_STEP2_WORKERS_T2" \
  --dump-ohlcv-raw "$LEGACY_STEP2_DUMP_RAW" \
  --pause-sec "$LEGACY_STEP2_PAUSE_SEC" \
  --min-adv-usd 750000 \
  --min-atr-pct 0.02 \
  --max-atr-pct 0.10 \
  --min-vol-persist 0.50 \
  --min-capability 0.25 \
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

# Step 3: VWAP Behavior (T1 then T2)
"$PY" "$ROOT_DIR/scripts/step3_vwap_behavior.py" \
  --in-csv "$STEP2_T1" \
  --out-dir "$ROOT_DIR/data/outputs" \
  --source alphavantage \
  --lookback-days 260 \
  --cache-dir "$ROOT_DIR/data/cache/ohlcv" \
  --cache-fresh-days 1 \
  --refresh-buffer-bdays 3 \
  --rank-mode lanes \
  --min-travel-60d 0.20 \
  --min-vol-persist 0.40 \
  --pause-sec 0.1 \
  --anchor latest \
  ${STEP3_DATE_ARGS[@]+"${STEP3_DATE_ARGS[@]}"} \
  --verbose \
  --show-top 25

"$PY" "$ROOT_DIR/scripts/step3_vwap_behavior.py" \
  --in-csv "$STEP2_T2" \
  --out-dir "$ROOT_DIR/data/outputs" \
  --source alphavantage \
  --lookback-days 260 \
  --cache-dir "$ROOT_DIR/data/cache/ohlcv" \
  --cache-fresh-days 1 \
  --refresh-buffer-bdays 3 \
  --rank-mode lanes \
  --min-travel-60d 0.15 \
  --min-vol-persist 0.30 \
  --pause-sec 0.1 \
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

# Step 4: Market Regime (shared)
"$PY" "$ROOT_DIR/scripts/step4_market_regime.py" \
  --out-dir "$ROOT_DIR/data/outputs" \
  --cache-dir "$ROOT_DIR/data/market_raw" \
  --cache-fresh-bdays 0 \
  ${STEP4_DATE_ARGS[@]+"${STEP4_DATE_ARGS[@]}"} \
  --verbose

STEP4_CSV="$(ls -1t "$ROOT_DIR/data/outputs"/step4_market_regime_*.csv 2>/dev/null | head -n 1)"
if [ -z "${STEP4_CSV}" ]; then
  echo "ERROR: Step 4 market regime output not found in $ROOT_DIR/data/outputs"
  exit 1
fi

# Step 5: Entry Trigger (T1 then T2)
"$PY" "$ROOT_DIR/scripts/step5_entry_trigger.py" \
  --in-csv "$STEP3_T1" \
  --out-dir "$ROOT_DIR/data/outputs" \
  --scan-days 1 \
  --lookback-days 365 \
  --cons-bars 10 \
  --buffer-pct 0.001 \
  --buffer-atr-mult 0.5 \
  --buffer-cap-pct 0.02 \
  --breakout-range-max-pct 0.15 \
  --accept-closes 2 \
  --vol-ma 20 \
  --vol-mult 1.25 \
  --vwap-pin-pct 0.003 \
  --range-max-pct 0.12 \
  --edge-pct 0.02 \
  --vol-build-mult 1.05 \
  --latent-vwap-min 0.01 \
  --latent-compression-min 20 \
  --latent-volpersist-min 0.60 \
  --latent-absorption-min 0 \
  --latent-trigger-bps 20 \
  --max-anomaly-age-bdays 25 \
  --anomaly-anchor-pre-bdays 5 \
  --anomaly-anchor-post-bdays 25 \
  ${STEP5_DATE_ARGS[@]+"${STEP5_DATE_ARGS[@]}"} \
  --cache-dir "$ROOT_DIR/data/cache/ohlcv" \
  --verbose \
  --show-top 50 \
  --enable-watchlist \
  --skip-5b

"$PY" "$ROOT_DIR/scripts/step5_entry_trigger.py" \
  --in-csv "$STEP3_T2" \
  --out-dir "$ROOT_DIR/data/outputs" \
  --scan-days 1 \
  --lookback-days 365 \
  --cons-bars 10 \
  --buffer-pct 0.001 \
  --buffer-atr-mult 0.5 \
  --buffer-cap-pct 0.02 \
  --breakout-range-max-pct 0.22 \
  --accept-closes 2 \
  --vol-ma 20 \
  --vol-mult 1.10 \
  --vwap-pin-pct 0.005 \
  --range-max-pct 0.20 \
  --edge-pct 0.02 \
  --vol-build-mult 1.05 \
  --latent-vwap-min 0.01 \
  --latent-compression-min 10 \
  --latent-volpersist-min 0.50 \
  --latent-absorption-min 0 \
  --latent-trigger-bps 15 \
  --max-anomaly-age-bdays 25 \
  --anomaly-anchor-pre-bdays 5 \
  --anomaly-anchor-post-bdays 25 \
  ${STEP5_DATE_ARGS[@]+"${STEP5_DATE_ARGS[@]}"} \
  --cache-dir "$ROOT_DIR/data/cache/ohlcv" \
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

if [ "$RUN_STEP7" = "1" ]; then
  # Step7 equity can be provided by env (for cron). Interactive prompt only on TTY.
  STEP7_EQUITY="${STEP7_EQUITY:-}"
  if [ -z "${STEP7_EQUITY}" ] && [ -t 0 ]; then
    read -r -p "Enter equity value for Step 7 (--equity) [default 10000]: " STEP7_EQUITY
  fi
  if [ -z "${STEP7_EQUITY}" ]; then
    STEP7_EQUITY=10000
  fi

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
    --watch-tail-if-no-entry 5 \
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
    --watch-tail-if-no-entry 5 \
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
      --email-theme legacy \
      --report-label "$LEGACY_CORE_REPORT_LABEL" \
      --verbose || echo "[legacy run_all] WARN: legacy core orders email failed"
  fi
else
  echo "[legacy run_all] Step7 disabled via RUN_STEP7=0"
fi

if [ "$RUN_STEP7C_INTRADAY" = "1" ]; then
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
else
  echo "[legacy run_all] Step7c intraday disabled via RUN_STEP7C_INTRADAY=0"
fi
