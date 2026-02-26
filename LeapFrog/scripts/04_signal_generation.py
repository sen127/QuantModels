"""Step 04: Rational Signal Generation
Optimized loop reordering, T+1 confirmation, and Kill Switches.
"""

import datetime as dt
import os
import pandas as pd
import math

from LeapFrog.lib import fundamentals, io_utils, logging_utils, ohlcv, signal_rules
from utilities.data_access.ohlcv_daily import get_ohlcv_daily

SIGNAL_HISTORY_PATH = "LeapFrog/data/signals/step04_history.parquet"

def _refresh_ohlcv(tickers: list[str], start_date: dt.date, end_date: dt.date, provider: str = "alphavantage") -> None:
    if not tickers:
        return
    uniq = sorted({str(t).strip().upper() for t in tickers if str(t).strip()})
    if not uniq:
        return
    os.environ.setdefault("QM_LEAPFROG_OHLCV_CACHE_DIR", "LeapFrog/data/cache/ohlcv_daily")

    source_order = str(
        os.getenv(
            "QM_LEAPFROG_OHLCV_SOURCE_ORDER",
            os.getenv("QM_SOURCE_ORDER", "cache,db,vendor"),
        )
    ).strip() or "cache,db,vendor"
    get_ohlcv_daily(
        uniq,
        start_date,
        end_date,
        provider_preference=str(provider or "alphavantage"),
        source_order_override=source_order,
        allow_db_writes=False,
    )

def main():
    # Determine run mode from environment variable, default to 'backtest'
    run_mode = os.environ.get("LEAPFROG_MODE", "backtest").lower()
    min_bars = 60 if run_mode == "live" else 252
    log_path = f"LeapFrog/data/logs/04_signal_generation_{run_mode}.log"
    log = logging_utils.get_logger(log_path)
    log(message=f"Running in {run_mode.upper()} mode with min_bars={min_bars}")

    table_df = io_utils.read_parquet("LeapFrog/data/outputs/step03_latest.parquet")
    if table_df is None or table_df.empty:
        log(message="No events to process.")
        empty_signals = pd.DataFrame()
        empty_rejects = pd.DataFrame()
        io_utils.write_parquet(empty_signals, "LeapFrog/data/outputs/step04_latest.parquet")
        io_utils.write_step_artifacts(empty_signals, "step04")
        io_utils.write_parquet(empty_rejects, "LeapFrog/data/outputs/step04_rejects_latest.parquet")
        io_utils.write_step_artifacts(empty_rejects, "step04_rejects")
        return

    signals = []
    debug_rejects = []
    today = dt.date.today()
    mcap_cache: dict[tuple[str, str], float] = {}
    history_cache: dict[str, pd.DataFrame | None] = {}
    allowed_event_types = {
        "REGISTERED_DIRECT",
        "FOLLOW_ON_BOUGHT_DEAL",
        "PIPE_PRIVATE_PLACEMENT",
        "FOLLOW_ON_UNDERWRITTEN",
    }

    def reject(ev: dict, reason: str, extra: dict | None = None):
        row = {"event_id": ev.get("event_id"), "ticker": ev.get("ticker"), "trade_date": ev.get("announce_date"), "reason": reason}
        if extra: row.update(extra)
        debug_rejects.append(row)

    # --- 1. SURGICAL FILTERING (No API yet) ---
    candidates = []
    for r in io_utils.to_rows(table_df):
        ticker = r.get("ticker")
        event_date = r.get("announce_date")
        if not ticker or ticker == "NONE": continue

        event_type = str(r.get("event_type") or "").strip().upper()
        if event_type not in allowed_event_types:
            reject(r, "disallowed_event_type")
            continue

        # Terms must exist for tradable supply-shock events
        offering_usd = float(r.get("offering_usd") or 0.0)
        if offering_usd <= 0:
            reject(r, "terms_missing_offering_usd")
            continue

        headline = str(r.get("headline") or "")
        h_up = headline.upper()

        # Hard non-offering / keyword-noise filters (prevents Piper/insider/analyst junk)
        if "UPGRADED" in h_up or "INITIATED" in h_up or "OVERWEIGHT" in h_up or "UNDERWEIGHT" in h_up or "NEUTRAL" in h_up:
            reject(r, "non_offering_news")
            continue
        if "SCHEDULE 13D" in h_up or "13D" in h_up or "13G" in h_up or "BENEFICIAL OWNERSHIP" in h_up:
            reject(r, "non_offering_news")
            continue
        if "SURRENDERS" in h_up and "TAX" in h_up:
            reject(r, "non_offering_news")
            continue

        # ATM should not be treated as PIPE
        if event_type == "PIPE_PRIVATE_PLACEMENT" and " ATM" in h_up:
            reject(r, "atm_capacity_skip")
            continue

        # Convertible preferred / non-common equity should not be treated as plain PIPE
        if "CONVERTIBLE PREFERRED" in h_up or "PREFERRED STOCK" in h_up:
            reject(r, "not_common_equity")
            continue

        reasons = r.get("reasons")
        if isinstance(reasons, (list, tuple, set)) and "non_offering_news" in reasons:
            reject(r, "non_offering_news")
            continue
        if isinstance(reasons, str) and "non_offering_news" in reasons:
            reject(r, "non_offering_news")
            continue

        # A) Latency Gate (72h) - Prevents calling API for old history
        try:
            ev_dt = pd.to_datetime(event_date).date()
            if (today - ev_dt).days > 3:
                continue 
        except: continue

        # B) Structural Gates (Event Type / Dilution / MCap) - Local Data Only
        try:
            key = (str(ticker).upper(), str(event_date))
            if key in mcap_cache:
                market_cap = mcap_cache[key]
            else:
                market_cap = float(fundamentals.load_market_cap(ticker, event_date) or 0)
                mcap_cache[key] = market_cap
            mdata_init = {"market_cap": market_cap, "adv_usd_20d": 10_000_000, "price": 0}
            score, reason = signal_rules.score_event(r, mdata_init)
            if reason:
                reject(r, reason)
                continue
            
            # If it passes local structural check, it's a candidate for API refresh
            candidates.append((r, market_cap))
        except: continue

    # --- 2. SURGICAL API REFRESH (Only for qualified candidates) ---
    if candidates:
        tickers_to_refresh = list(set([c[0].get("ticker") for c in candidates]))
        print(f">>> Qualified candidates found. Calling API for {len(tickers_to_refresh)} tickers...")
        _refresh_ohlcv(tickers_to_refresh, today - dt.timedelta(days=10), today)

    # --- 3. FINAL SIGNAL GENERATION (With real OHLCV) ---
    for r, market_cap in candidates:
        ticker = r.get("ticker")
        event_date = r.get("announce_date")
        tkey = str(ticker).strip().upper()

        if tkey in history_cache:
            df_t = history_cache[tkey]
        else:
            try:
                df_t = ohlcv.load_ticker_history(ticker, min_bars=min_bars)
            except (ValueError, FileNotFoundError):
                df_t = None
            history_cache[tkey] = df_t

        if df_t is None or df_t.empty:
            reject(r, "insufficient_ohlcv")
            continue
        
        day0 = ohlcv.get_row_on_or_before(df_t, event_date)
        if day0 is None:
            reject(r, "missing_ohlcv_prior")
            continue
            
        adv_usd = float(day0.get("adv_usd_20d", 0))
        price = float(day0["close"])
        
        # C) Price Floor Kill Switch
        if price < 1.0:
            reject(r, "price_too_low", {"price": price})
            continue

        mdata = {"market_cap": market_cap, "adv_usd_20d": adv_usd, "price": price}
        offering_usd = float(r.get("offering_usd") or 0.0)
        dilution_pct = (offering_usd / market_cap * 100.0) if (offering_usd > 0 and market_cap > 0) else None
        
        # Final Score Re-check with real Price/ADV
        score, reason = signal_rules.score_event(r, mdata)
        if reason:
            reject(r, reason)
            continue
        if score < 40:
            reject(r, "score_too_low", {"score": score})
            continue

        # D) Target Depletion Kill Switch
        target = signal_rules.calculate_structural_target(r, mdata)
        if target and price <= target:
            reject(r, "already_hit_target")
            continue

        # DD) Reward/Risk (RR) Hard Gate
        # For SHORT: Risk = Stop - Entry, Reward = Entry - Target
        # Use a preliminary stop of 10% for watchlist RR check if real ATR not yet available
        atr20_temp = float(day0.get("atr_20", day0.get("atr_14", 0)))
        entry_temp = price
        stop_temp = entry_temp + (1.5 * atr20_temp) if atr20_temp > 0 else entry_temp * 1.10
        target_temp = target if target else 0
        
        risk_temp = stop_temp - entry_temp
        reward_temp = entry_temp - target_temp
        rr_temp = reward_temp / risk_temp if risk_temp > 0 else 0
        
        # Load min_rr from config if possible, else 0.75
        min_rr = 0.75
        try:
            import yaml
            conf_path = os.path.join(os.path.dirname(__file__), "..", "config", "config.yaml")
            if os.path.exists(conf_path):
                with open(conf_path, "r") as f:
                    cfg_data = yaml.safe_load(f)
                    min_rr = cfg_data.get("risk", {}).get("min_entry_rr", 0.75)
        except: pass

        if rr_temp < min_rr:
            reject(r, "low_rr_reject", {"rr": round(rr_temp, 2)})
            continue

        # E) Entry Gating (T+1 Confirmation)
        df_t = df_t.sort_values("date")
        pos = df_t.index.get_loc(day0.name)
        
        warnings = []
        signal_state = "WATCHLIST"
        
        if pos + 1 >= len(df_t):
            # This is a T+0 or mid-T+1 candidate
            signals.append({
                "ticker": ticker, "event_id": r["event_id"], "side": "SHORT",
                "entry_model": "T1_CLOSE_CONFIRM", "entry_level": round(price, 4),
                "stop_level": round(price * 1.10, 4), # Dummy stop for watchlist
                "target1": round(target, 4) if target else 0,
                "signal_state": "WATCHLIST", "warnings": "WAITING_FOR_T1_CONFIRM",
                "time_stop_bdays": 10, "trailing_stop_active_day": 5,
                "size_mult": signal_rules.calculate_size_mult(adv_usd),
                "strength_score": score, "confidence": r.get("confidence", "MED"),
                "offering_usd": offering_usd if offering_usd > 0 else None,
                "market_cap": market_cap if market_cap > 0 else None,
                "dilution_pct": dilution_pct,
            })
            continue
        
        day1 = df_t.iloc[pos + 1]
        d1_close = float(day1["close"])
        d0_low = float(day0["low"])

        if d1_close < d0_low:
            signal_state = "ACTIVE"
        else:
            warnings.append("WAITING_FOR_T1_CONFIRM")

        # F) Warning System (No kill)
        if signal_rules.is_squeeze_risk(day0, day1):
            warnings.append("HIGH_SQUEEZE_RISK")
        if (float(day1["open"]) - price) / price < -0.08:
            warnings.append("ALREADY_MOVED_HEAVY")

        # G) Build Final Signal
        atr20 = float(day0.get("atr_20", day0.get("atr_14", 0)))
        signals.append({
            "ticker": ticker, "event_id": r["event_id"], "side": "SHORT",
            "entry_model": "T1_CLOSE_CONFIRM", "entry_level": round(d1_close, 4),
            "stop_level": round(d1_close + (1.5 * atr20), 4),
            "target1": round(target, 4) if target else 0,
            "signal_state": signal_state, "warnings": ",".join(warnings),
            "time_stop_bdays": 10, "trailing_stop_active_day": 5,
            "size_mult": signal_rules.calculate_size_mult(adv_usd),
            "strength_score": score, "confidence": r.get("confidence", "MED"),
            "offering_usd": offering_usd if offering_usd > 0 else None,
            "market_cap": market_cap if market_cap > 0 else None,
            "dilution_pct": dilution_pct,
        })

    # --- 4. DEDUPLICATION & PERSISTENCE ---
    signals_df = pd.DataFrame(signals)
    if not signals_df.empty:
        signals_df = signals_df.sort_values("strength_score", ascending=False).drop_duplicates(subset=["ticker"])
    
    io_utils.write_step_artifacts(signals_df, "step04")
    io_utils.write_step_artifacts(pd.DataFrame(debug_rejects), "step04_rejects")
    # Ensure *_latest outputs reflect this run only (not same-day append behavior).
    io_utils.write_csv(signals_df, "LeapFrog/data/outputs/step04_latest.csv")
    io_utils.write_csv(pd.DataFrame(debug_rejects), "LeapFrog/data/outputs/step04_rejects_latest.csv")
    io_utils.write_parquet(signals_df, "LeapFrog/data/outputs/step04_latest.parquet")
    io_utils.write_parquet(pd.DataFrame(debug_rejects), "LeapFrog/data/outputs/step04_rejects_latest.parquet")
    print(f"[step04] Signals: {len(signals_df)} | Rejects: {len(debug_rejects)}")

if __name__ == "__main__":
    main()
