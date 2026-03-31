#!/usr/bin/env bash
set -euo pipefail

header() {
  local msg="$1"
  echo -e "\n${BOLD}${GREEN}==> ${msg}${NC}\n"
}

# --- UI THEME ---
GREEN='\033[0;32m'
CYAN='\033[0;36m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
BOLD='\033[1m'
NC='\033[0m' 

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="/usr/local/bin/python3"

# --- DIRECTORIES ---
ATS_DIR="$ROOT_DIR/data/ats_raw"
OUT_DIR="$ROOT_DIR/data/outputs"
CACHE_OHLCV="$ROOT_DIR/data/cache/ohlcv"
MARKET_RAW="$ROOT_DIR/data/market_raw"
ARCHIVE_RUNS="$ROOT_DIR/data/archive/runs"

mkdir -p "$ATS_DIR" "$OUT_DIR" "$CACHE_OHLCV" "$MARKET_RAW" "$ARCHIVE_RUNS"

# ------------------------------------------------------------------------------
# INTERACTIVE GATE KEEPER
# ------------------------------------------------------------------------------
manage_params() {
    local step_name="$1"
    shift
    local params=("$@")
    
    while true; do
        printf "\n${BOLD}${YELLOW}=== CONFIGURATION: %s ===${NC}\n" "$step_name"
        local i=1
        for p in "${params[@]}"; do
            # Format: Variable|Definition|CurrentValue
            local var_name="${p%%|*}"
            local rem="${p#*|}"
            local definition="${rem%%|*}"
            printf "${CYAN}%2d)${NC} ${BOLD}%-20s${NC} : ${YELLOW}%-8s${NC} | %s\n" \
                   "$i" "$var_name" "${!var_name}" "$definition"
            ((i++))
        done
        printf "\n${GREEN}[R] RUN STEP${NC} | ${RED}[B] BACK TO MAIN${NC} | ${RED}[X] EXIT${NC}\n"
        
        read -r -p "Select option to edit or action: " choice
        case "${choice,,}" in
            r) return 0 ;;
            b) return 1 ;;
            x) exit 0 ;;
            [0-9]*)
                local idx=$((choice-1))
                if [ $idx -lt ${#params[@]} ]; then
                    local var_name="${params[$idx]%%|*}"
                    read -r -p "Enter new value for $var_name: " new_val
                    eval "$var_name=\"$new_val\""
                fi
                ;;
        esac
    done
}

# ------------------------------------------------------------------------------
# STEP DEFINITIONS (With Detailed Logic)
# ------------------------------------------------------------------------------

# Step 1 Parameters
S1_LOOKBACK=12; S1_MIN_HIST=6; S1_VENUES=3; S1_SHARES=50000; S1_ALPHA=0.35

# Step 2 Parameters
S2_ADV=2000000; S2_ATR_MAX=0.08; S2_CACHE_AGE=0; S2_BUFF=0

# Step 3 Parameters
S3_LOOKBACK=180; S3_FRESH=1; S3_BUFF=10; S3_TOP=25

# Step 4 Parameters
S4_LOOKBACK=260; S4_SPY="SPY"; S4_QQQ="QQQ"; S4_IWM="IWM"

# Step 5 Parameters
S5_SCAN=1; S5_CONS=10; S5_B_MAX=0.15; S5_ACC=2; S5_VOL=1.25; S5_PIN=0.003; S5_MAX_AGE=25

# Step 7 Parameters
S7_RISK=50; S7_MIN_TRADES=3; S7_FILL_MULT=0.25

# Step 6 Parameters
S6_RISK_DOLLARS=50

# Step 8 Parameters
S8_MODE="BOTH"

# ------------------------------------------------------------------------------
# CORE PIPELINE LOGIC
# ------------------------------------------------------------------------------
run_full_pipeline() {
    local t=$1
    
    # --- STEP 1 ---
    local s1_p=("S1_LOOKBACK|Baseline weeks for volume norm|${S1_LOOKBACK}" 
                "S1_MIN_HIST|Min weeks of ATS data required|${S1_MIN_HIST}"
                "S1_VENUES|Min unique dark pools required|${S1_VENUES}"
                "S1_SHARES|Weekly liquidity floor (shares)|${S1_SHARES}"
                "S1_ALPHA|Venue breadth urgency weight|${S1_ALPHA}")
    manage_params "Step 1: ATS Anomaly (Tier $t)" "${s1_p[@]}" && \
    $PY "$ROOT_DIR/scripts/step1_ats_anomaly.py" --ats-dir "$ATS_DIR" --out-dir "$OUT_DIR" \
        --tier-mode "$t" --exclude-etf --lookback $S1_LOOKBACK --min-history $S1_MIN_HIST \
        --min-venues $S1_VENUES --min-weekly-shares $S1_SHARES --venue-alpha $S1_ALPHA --verbose && \
    cp -p "$(ls -1t "$OUT_DIR"/step1_candidates_*_"${t}".csv 2>/dev/null | head -n 1)" "$OUT_DIR/step1_${t}.csv" || true

    # --- STEP 2 ---
    local s2_p=("S2_ADV|Min average daily volume|${S2_ADV}"
                "S2_ATR_MAX|Max volatility cap (8%%=0.08)|${S2_ATR_MAX}"
                "S2_CACHE_AGE|Max cache age (0=Force refresh)|${S2_CACHE_AGE}")
    manage_params "Step 2: Liquidity Filter (Tier $t)" "${s2_p[@]}" && \
    $PY "$ROOT_DIR/scripts/step2_liquidity_vol.py" --in-csv "$OUT_DIR/step1_${t}.csv" \
        --out-dir "$OUT_DIR" --source yahoo --lookback-days 260 --cache-dir "$CACHE_OHLCV" \
        --min-adv $S2_ADV --max-atr-pct $S2_ATR_MAX --max-cache-age-days $S2_CACHE_AGE --verbose && \
    cp -p "$(ls -1t "$OUT_DIR"/step2_tradable_*_"${t}".csv 2>/dev/null | head -n 1)" "$OUT_DIR/step2_${t}.csv" || true

    # --- STEP 3 ---
    local s3_p=("S3_LOOKBACK|Price lookback days|${S3_LOOKBACK}"
                "S3_FRESH|Days before cache is stale|${S3_FRESH}"
                "S3_TOP|Spotlight count in logs|${S3_TOP}")
    manage_params "Step 3: VWAP Behavior (Tier $t)" "${s3_p[@]}" && \
    $PY "$ROOT_DIR/scripts/step3_vwap_behavior.py" --in-csv "$OUT_DIR/step2_${t}.csv" \
        --out-dir "$OUT_DIR" --asof-date "$ASOF_DATE" --lookback-days $S3_LOOKBACK \
        --cache-dir "$CACHE_OHLCV" --cache-fresh-days $S3_FRESH --rank-mode lanes --verbose --show-top $S3_TOP && \
    cp -p "$(ls -1t "$OUT_DIR"/step3_ranked_*_"${t}".csv 2>/dev/null | head -n 1)" "$OUT_DIR/step3_${t}.csv" || true

    # --- STEP 4 (Market Regime) ---
    header "Step 4: Market Regime (shared)"
    $PY "$ROOT_DIR/scripts/step4_market_regime.py" \
        --out-dir "$OUT_DIR" \
        --asof-date "$ASOF_DATE" \
        --lookback-days $S4_LOOKBACK \
        --cache-dir "$CACHE_OHLCV" \
        --spy $S4_SPY --qqq $S4_QQQ --iwm $S4_IWM --verbose

    # Keep a stable pointer to latest step4
    if ls -1 "$OUT_DIR"/step4_* 1>/dev/null 2>&1; then
        cp -p "$(ls -1t "$OUT_DIR"/step4_* | head -n 1)" "$OUT_DIR/step4.csv" || true
    fi

    # --- STEP 5 ---
    local s5_p=("S5_SCAN|Scan days (1=Live, 20=Watch)|${S5_SCAN}"
                "S5_CONS|Bars in consolidation range|${S5_CONS}"
                "S5_B_MAX|Max breakout range %% (0.15=15%%)|${S5_B_MAX}"
                "S5_ACC|Consecutive closes to confirm|${S5_ACC}"
                "S5_VOL|Volume spike multiplier|${S5_VOL}"
                "S5_PIN|VWAP pin tightness (0.003=0.3%%)|${S5_PIN}"
                "S5_MAX_AGE|Max days since ATS anomaly|${S5_MAX_AGE}")
    manage_params "Step 5: Entry Trigger (Tier $t)" "${s5_p[@]}" && \
    $PY "$ROOT_DIR/scripts/step5_entry_trigger.py" --in-csv "$OUT_DIR/step3_${t}.csv" \
        --out-dir "$OUT_DIR" --asof-date "$ASOF_DATE" --scan-days $S5_SCAN --cons-bars $S5_CONS \
        --breakout-range-max-pct $S5_B_MAX --accept-closes $S5_ACC --vol-mult $S5_VOL \
        --vwap-pin-pct $S5_PIN --max-anomaly-age-bdays $S5_MAX_AGE --cache-dir "$CACHE_OHLCV" --verbose && \
    cp -p "$(ls -1t "$OUT_DIR"/step5_signals_*_"${t}".csv 2>/dev/null | head -n 1)" "$OUT_DIR/step5_${t}.csv" || true

    # --- STEP 6 ---
    header "Step 6: Portfolio Builder (Tier $t)"
    $PY "$ROOT_DIR/scripts/step6_portfolio_builder.py" \
        --in-csv "$OUT_DIR/step5_${t}.csv" \
        --out-dir "$OUT_DIR" \
        --asof-date "$ASOF_DATE" \
        --risk-dollars $S6_RISK_DOLLARS \
        --verbose && \
    cp -p "$(ls -1t "$OUT_DIR"/step6_*_"${t}".csv 2>/dev/null | head -n 1)" "$OUT_DIR/step6_${t}.csv" || true

    # --- STEP 7 ---
    header "Step 7: Rank Allocator (Tier $t)"
    $PY "$ROOT_DIR/scripts/step7_rank_allocator.py" \
        --in-csv "$OUT_DIR/step5_${t}.csv" \
        --out-dir "$OUT_DIR" \
        --asof-date "$ASOF_DATE" \
        --risk-dollars $S7_RISK \
        --side BOTH \
        --min-trades $S7_MIN_TRADES \
        --fill-min-trades-from WATCH \
        --fill-risk-mult $S7_FILL_MULT \
        --include-tier0 \
        --regime-csv "$OUT_DIR/step4.csv" \
        --verbose && \
    cp -p "$(ls -1t "$OUT_DIR"/step7_trade_sheet_*_"${t}".csv 2>/dev/null | head -n 1)" "$OUT_DIR/step7_${t}.csv" || true

    # --- STEP 8 ---
    header "Step 8: Live Monitor (Tier $t)"
    $PY "$ROOT_DIR/scripts/step8_live_monitor.py" \
        --in-csv "$OUT_DIR/step7_${t}.csv" \
        --out-dir "$OUT_DIR" \
        --asof-date "$ASOF_DATE" \
        --mode "$S8_MODE" \
        --cache-dir "$CACHE_OHLCV" \
        --verbose && \
    cp -p "$(ls -1t "$OUT_DIR"/step8_*_"${t}".csv 2>/dev/null | head -n 1)" "$OUT_DIR/step8_${t}.csv" || true
}

# ------------------------------------------------------------------------------
# MAIN EXECUTION THREAD
# ------------------------------------------------------------------------------
header "HONEYDEW RUN ORCHESTRATOR"
ASOF_DATE="$(date +"%Y-%m-%d")"
read -r -p "$(printf "${YELLOW}?? Enter As-Of Date [${ASOF_DATE}]: ${NC}")" input_date
ASOF_DATE="${input_date:-$ASOF_DATE}"

echo -e "Universe: 1) T2  2) T1  3) BOTH"
read -r -p "Choice [1]: " tc
TIER_VAL="T2"; [[ "${tc:-1}" == "2" ]] && TIER_VAL="T1"; [[ "${tc:-1}" == "3" ]] && TIER_VAL="BOTH"

if [[ "$TIER_VAL" == "BOTH" ]]; then
    run_full_pipeline "T2"
    run_full_pipeline "T1"
else
    run_full_pipeline "$TIER_VAL"
fi

# Step 9/10 Automatic Generation
if [[ -f "$ROOT_DIR/data/trades/broker_fills_log.parquet" ]]; then
    header "GENERATE INSTITUTIONAL REPORTS"
    $PY "$ROOT_DIR/scripts/generate_institutional_report.py" --mode MONTHLY
    $PY "$ROOT_DIR/scripts/generate_institutional_report.py" --mode QUARTERLY
fi