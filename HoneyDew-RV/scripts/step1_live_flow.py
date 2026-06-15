from __future__ import annotations

import argparse
from dataclasses import dataclass
import os
from pathlib import Path
from typing import Iterable
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd

try:
    from utilities.data_access.ohlcv_daily import get_ohlcv_daily
except Exception:
    get_ohlcv_daily = None

try:
    from utilities.postgres import query_postgres_df
except Exception:
    query_postgres_df = None

try:
    from utilities.data_access.ohlcv_intraday import get_ohlcv_intraday_15m
except Exception:
    get_ohlcv_intraday_15m = None

EPS = 1e-9


@dataclass
class Params:
    out_dir: Path
    asof_date: pd.Timestamp
    tier_mode: str
    lookback_bdays: int
    min_history: int
    min_price: float
    min_adv_usd: float
    min_market_cap: float
    strict_market_cap: bool
    min_atr_pct: float
    max_atr_pct: float
    pass_threshold: float
    watch_threshold: float
    max_candidates: int
    max_universe: int
    include_watch: bool
    provider: str
    source_order: list[str]
    universe_file: Path | None
    manual_tickers_file: Path | None
    manual_tickers: list[str]
    workers: int
    max_stale_bdays: int
    ats_mode: str
    ats_cap: float
    ats_min_history: int
    ats_conf_k: int
    feature_source: str
    intraday_lookback_days: int
    intraday_interval: str
    intraday_prefilter_top_n: int
    intraday_prefilter_relvol_min: float
    intraday_prefilter_zvol_min: float
    intraday_prefilter_min_coverage: float
    intraday_hard_min_coverage: float
    intraday_low_coverage_mode: str
    intraday_retry_source_order: str
    intraday_retry_probe_top_n: int


def _clip(x: pd.Series | float, lo: float = -1.0, hi: float = 1.0):
    if isinstance(x, pd.Series):
        return x.clip(lower=lo, upper=hi)
    return float(np.clip(x, lo, hi))


def _n(x: pd.Series) -> pd.Series:
    return _clip(x / 3.0, -1.0, 1.0)


def _l(x: pd.Series) -> pd.Series:
    safe = pd.to_numeric(x, errors="coerce").replace(0, np.nan)
    return _clip(np.log2(safe), -1.0, 1.0)


def _safe_symbol(s: str) -> str:
    return str(s).strip().upper().replace(" ", "")


def _read_universe_file(path: Path) -> list[str]:
    txt = path.read_text(encoding="utf-8", errors="ignore")
    raw = []
    for line in txt.splitlines():
        z = line.strip()
        if not z or z.startswith("#"):
            continue
        if "," in z:
            raw.extend([x.strip() for x in z.split(",") if x.strip()])
        else:
            raw.append(z)
    out = []
    for t in raw:
        t2 = _safe_symbol(t)
        if not t2:
            continue
        if t2 not in out:
            out.append(t2)
    return out


def _fallback_universe_from_db(asof_date: pd.Timestamp, max_universe: int) -> list[str]:
    if query_postgres_df is None:
        return []
    q = """
        SELECT ticker
        FROM (
            SELECT
                ticker,
                MAX(session_date) AS max_dt,
                AVG(close * volume) FILTER (WHERE session_date >= %s::date - INTERVAL '40 days') AS adv_usd_40
            FROM public.av_ohlcv_daily
            WHERE session_date <= %s
            GROUP BY ticker
        ) t
        WHERE max_dt >= %s::date - INTERVAL '10 days'
          AND COALESCE(adv_usd_40, 0) >= 500000
        ORDER BY adv_usd_40 DESC NULLS LAST
        LIMIT %s
    """
    try:
        df = query_postgres_df(q, params=[asof_date.date(), asof_date.date(), asof_date.date(), int(max_universe)])
    except Exception:
        return []
    if df is None or df.empty:
        return []
    tickers = []
    for t in df["ticker"].astype(str).tolist():
        t2 = _safe_symbol(t)
        if t2 and t2 not in tickers:
            tickers.append(t2)
    return tickers


def _load_universe(p: Params) -> list[str]:
    ticks: list[str] = []
    manual: list[str] = []
    if p.manual_tickers_file is not None and p.manual_tickers_file.exists():
        manual = _read_universe_file(p.manual_tickers_file)
    elif p.manual_tickers:
        manual = [str(t).upper().strip() for t in p.manual_tickers if str(t).strip()]

    if p.universe_file is not None and p.universe_file.exists():
        ticks = _read_universe_file(p.universe_file)
    if not ticks:
        ticks = _fallback_universe_from_db(p.asof_date, p.max_universe)
    if not ticks and not manual:
        raise ValueError("No ticker universe found (file missing/empty and DB fallback returned none)")

    manual_clean: list[str] = []
    for t in manual:
        t2 = _safe_symbol(t)
        if t2 and t2 not in manual_clean:
            manual_clean.append(t2)

    out: list[str] = list(manual_clean)
    for t in ticks:
        t2 = _safe_symbol(t)
        if t2 and t2 not in out:
            out.append(t2)
    return out[: p.max_universe]


def _load_market_cap_snapshot(universe: list[str], asof_date: pd.Timestamp) -> pd.DataFrame:
    cols = ["ticker", "market_cap_raw", "shares_out_raw"]
    if query_postgres_df is None or not universe:
        return pd.DataFrame(columns=cols)

    parts: list[pd.DataFrame] = []

    q_qt = """
        SELECT
            ticker,
            market_cap AS market_cap_raw,
            shares_outstanding AS shares_out_raw
        FROM public.qt_symbol_master
        WHERE ticker = ANY(%s)
          AND asof_date <= %s
    """
    try:
        qt = query_postgres_df(q_qt, params=[universe, asof_date.date()])
    except Exception:
        qt = pd.DataFrame(columns=cols)
    if qt is not None and not qt.empty:
        qt = qt.copy()
        qt["ticker"] = qt["ticker"].astype(str).str.upper().str.strip()
        qt = qt.drop_duplicates(subset=["ticker"], keep="last")
        parts.append(qt[cols])

    missing = universe
    if parts:
        hit = set(parts[0]["ticker"].astype(str).tolist())
        missing = [t for t in universe if t not in hit]

    if missing:
        q_av = """
            WITH latest AS (
                SELECT
                    ticker,
                    asof_date,
                    pulled_at,
                    "MarketCapitalization" AS market_cap_raw,
                    "SharesOutstanding" AS shares_out_raw,
                    ROW_NUMBER() OVER (
                        PARTITION BY ticker
                        ORDER BY asof_date DESC NULLS LAST, pulled_at DESC NULLS LAST
                    ) AS rn
                FROM public.av_company_overview_daily
                WHERE ticker = ANY(%s)
                  AND asof_date <= %s
            )
            SELECT
                ticker,
                market_cap_raw,
                shares_out_raw
            FROM latest
            WHERE rn = 1
        """
        try:
            av = query_postgres_df(q_av, params=[missing, asof_date.date()])
        except Exception:
            av = pd.DataFrame(columns=cols)
        if av is not None and not av.empty:
            av = av.copy()
            av["ticker"] = av["ticker"].astype(str).str.upper().str.strip()
            av = av.drop_duplicates(subset=["ticker"], keep="last")
            parts.append(av[cols])

    if not parts:
        return pd.DataFrame(columns=cols)
    out = pd.concat(parts, ignore_index=True)
    out["ticker"] = out["ticker"].astype(str).str.upper().str.strip()
    out = out.drop_duplicates(subset=["ticker"], keep="first")
    return out[cols].reset_index(drop=True)


def _prefilter_universe_by_price_mcap(universe: list[str], p: Params) -> tuple[list[str], dict[str, int]]:
    stats = {
        "input": int(len(universe)),
        "kept": int(len(universe)),
        "dropped_price": 0,
        "dropped_mcap": 0,
        "dropped_both": 0,
    }
    if not universe:
        return universe, stats
    if query_postgres_df is None:
        return universe, stats
    if float(p.min_price) <= 0 and float(p.min_market_cap) <= 0:
        return universe, stats

    snap = _load_market_cap_snapshot(universe, p.asof_date)
    snap_map = snap.copy()
    if not snap_map.empty:
        snap_map["ticker"] = snap_map["ticker"].astype(str).str.upper().str.strip()

    q = """
        SELECT
            u.ticker,
            px.close AS close
        FROM unnest(%s::text[]) AS u(ticker)
        LEFT JOIN LATERAL (
            SELECT d.close
            FROM public.av_ohlcv_daily d
            WHERE d.ticker = u.ticker
              AND d.session_date <= %s
            ORDER BY d.session_date DESC
            LIMIT 1
        ) px ON TRUE
    """

    try:
        raw = query_postgres_df(q, params=[universe, p.asof_date.date()])
    except Exception:
        return universe, stats
    if raw is None or raw.empty:
        return universe, stats

    d = raw.copy()
    d["ticker"] = d["ticker"].astype(str).str.upper().str.strip()
    if not snap_map.empty:
        d = d.merge(snap_map, on="ticker", how="left")
    else:
        d["market_cap_raw"] = np.nan
        d["shares_out_raw"] = np.nan
    d["close"] = pd.to_numeric(d.get("close"), errors="coerce")
    d["market_cap"] = pd.to_numeric(d.get("market_cap_raw"), errors="coerce")
    d["shares_outstanding"] = pd.to_numeric(d.get("shares_out_raw"), errors="coerce")

    mc_eff = d["market_cap"].copy()
    miss_mc = ~np.isfinite(mc_eff)
    if miss_mc.any():
        mc_eff.loc[miss_mc] = (
            pd.to_numeric(d.loc[miss_mc, "close"], errors="coerce")
            * pd.to_numeric(d.loc[miss_mc, "shares_outstanding"], errors="coerce")
        )
    d["market_cap_eff"] = mc_eff

    if float(p.min_price) > 0:
        price_ok = pd.to_numeric(d["close"], errors="coerce") >= float(p.min_price)
    else:
        price_ok = pd.Series(True, index=d.index)

    if float(p.min_market_cap) > 0:
        mc = pd.to_numeric(d["market_cap_eff"], errors="coerce")
        if bool(p.strict_market_cap):
            mcap_ok = mc >= float(p.min_market_cap)
        else:
            mcap_ok = (~np.isfinite(mc)) | (mc >= float(p.min_market_cap))
    else:
        mcap_ok = pd.Series(True, index=d.index)

    keep_mask = price_ok & mcap_ok
    d["price_fail"] = ~price_ok
    d["mcap_fail"] = ~mcap_ok
    stats["dropped_both"] = int((d["price_fail"] & d["mcap_fail"]).sum())
    stats["dropped_price"] = int((d["price_fail"] & ~d["mcap_fail"]).sum())
    stats["dropped_mcap"] = int((d["mcap_fail"] & ~d["price_fail"]).sum())

    keep_set = set(d.loc[keep_mask, "ticker"].astype(str).tolist())
    kept = [t for t in universe if t in keep_set]
    if not kept:
        return universe, stats

    stats["kept"] = int(len(kept))
    return kept, stats


def _load_ohlcv(universe: list[str], p: Params) -> pd.DataFrame:
    if get_ohlcv_daily is None:
        raise ImportError("utilities.data_access.ohlcv_daily.get_ohlcv_daily not available")

    start = (p.asof_date - pd.tseries.offsets.BDay(int(p.lookback_bdays))).date()
    end = p.asof_date.date()
    data = get_ohlcv_daily(
        universe,
        start,
        end,
        provider_preference=p.provider,
        source_order_override=p.source_order,
        # Keep status/db cache warm so no-data/not-found names are not retried every run.
        allow_db_writes=True,
    )
    if data is None or data.empty:
        return pd.DataFrame(columns=["ticker", "date", "open", "high", "low", "close", "volume"])
    d = data.copy()
    d["ticker"] = d["ticker"].astype(str).str.upper().str.strip()
    d["date"] = pd.to_datetime(d["date"], errors="coerce").dt.normalize()
    for c in ["open", "high", "low", "close", "volume"]:
        d[c] = pd.to_numeric(d[c], errors="coerce")
    d = d.dropna(subset=["ticker", "date", "open", "high", "low", "close", "volume"])
    d = d[d["date"] <= p.asof_date.normalize()].copy()
    return d.sort_values(["ticker", "date"]).reset_index(drop=True)


def _asof_intraday_end_ts(asof_date: pd.Timestamp) -> pd.Timestamp:
    now = pd.Timestamp.now(tz=None)
    if asof_date.normalize() >= now.normalize():
        return now.floor("min")
    return asof_date.normalize() + pd.Timedelta(hours=16)


def _load_intraday_volume_features(
    universe: list[str],
    p: Params,
    *,
    source_order_override: str | None = None,
) -> pd.DataFrame:
    cols = [
        "issueSymbolIdentifier",
        "live_relvol20",
        "live_relvol63",
        "live_zvol20",
        "live_dollar_z20",
        "live_p3",
        "live_volume",
        "live_last_ts",
    ]
    if get_ohlcv_intraday_15m is None or not universe:
        return pd.DataFrame(columns=cols)

    end_ts = _asof_intraday_end_ts(p.asof_date)
    start_ts = end_ts - pd.Timedelta(days=max(7, int(p.intraday_lookback_days)))

    prev_source_order = os.environ.get("QM_INTRADAY_SOURCE_ORDER")
    try:
        if source_order_override:
            os.environ["QM_INTRADAY_SOURCE_ORDER"] = str(source_order_override).strip()
        raw = get_ohlcv_intraday_15m(
            universe,
            start_ts,
            end_ts,
            bar_interval=str(p.intraday_interval),
        )
    except Exception:
        return pd.DataFrame(columns=cols)
    finally:
        if source_order_override:
            if prev_source_order is None:
                os.environ.pop("QM_INTRADAY_SOURCE_ORDER", None)
            else:
                os.environ["QM_INTRADAY_SOURCE_ORDER"] = prev_source_order

    if raw is None or raw.empty:
        return pd.DataFrame(columns=cols)

    d = raw.copy()
    d["ticker"] = d["ticker"].astype(str).str.upper().str.strip()
    d["ts"] = pd.to_datetime(d["ts"], errors="coerce")
    for c in ["open", "high", "low", "close", "volume"]:
        d[c] = pd.to_numeric(d[c], errors="coerce")
    d = d.dropna(subset=["ticker", "ts", "close", "volume"])
    if d.empty:
        return pd.DataFrame(columns=cols)

    # Keep regular market-hours bars only to avoid pre/post-market skew.
    hhmm = d["ts"].dt.hour * 60 + d["ts"].dt.minute
    d = d[(hhmm >= 570) & (hhmm <= 960)].copy()
    if d.empty:
        return pd.DataFrame(columns=cols)

    rows: list[dict[str, object]] = []
    for ticker, g in d.groupby("ticker", sort=False):
        z = g.sort_values("ts").copy()
        if len(z) < 25:
            continue
        vol = pd.to_numeric(z["volume"], errors="coerce")
        close = pd.to_numeric(z["close"], errors="coerce")
        dol = close * vol
        z["session_date"] = z["ts"].dt.normalize()
        z["bar_idx"] = z.groupby("session_date").cumcount()
        z["cum_vol"] = vol.groupby(z["session_date"]).cumsum()
        z["cum_dol"] = dol.groupby(z["session_date"]).cumsum()

        last_idx = z.index[-1]
        last_row = z.loc[last_idx]
        last_day = pd.to_datetime(last_row["session_date"], errors="coerce")
        last_bar_idx = int(pd.to_numeric(last_row["bar_idx"], errors="coerce"))

        hist_same_slot = z[
            (z["session_date"] < last_day) & (pd.to_numeric(z["bar_idx"], errors="coerce") == last_bar_idx)
        ].copy()

        live_rel20 = np.nan
        live_rel63 = np.nan
        live_z20 = np.nan
        live_dz20 = np.nan
        live_p3 = np.nan

        hist_cum_vol = pd.to_numeric(hist_same_slot.get("cum_vol"), errors="coerce").dropna()
        hist_cum_dol = pd.to_numeric(hist_same_slot.get("cum_dol"), errors="coerce").dropna()
        live_cum_vol = float(pd.to_numeric(last_row.get("cum_vol"), errors="coerce"))
        live_cum_dol = float(pd.to_numeric(last_row.get("cum_dol"), errors="coerce"))

        if len(hist_cum_vol) >= 5 and np.isfinite(live_cum_vol):
            med20 = float(hist_cum_vol.tail(20).median())
            med63 = float(hist_cum_vol.tail(63).median())
            mu20 = float(hist_cum_vol.tail(20).mean())
            sd20 = float(hist_cum_vol.tail(20).std(ddof=0))

            if np.isfinite(med20) and med20 > 0:
                live_rel20 = live_cum_vol / med20
            if np.isfinite(med63) and med63 > 0:
                live_rel63 = live_cum_vol / med63
            if np.isfinite(mu20) and np.isfinite(sd20) and sd20 > 0:
                live_z20 = (live_cum_vol - mu20) / sd20

            if len(hist_cum_dol) >= 5 and np.isfinite(live_cum_dol):
                mu_d20 = float(hist_cum_dol.tail(20).mean())
                sd_d20 = float(hist_cum_dol.tail(20).std(ddof=0))
                if np.isfinite(mu_d20) and np.isfinite(sd_d20) and sd_d20 > 0:
                    live_dz20 = (live_cum_dol - mu_d20) / sd_d20

            if np.isfinite(med20) and med20 > 0:
                live_p3 = float((hist_cum_vol.tail(3) / med20 > 1.3).mean()) if len(hist_cum_vol) >= 2 else np.nan
        else:
            # Fallback when same-slot history is too shallow: use recent-bar normalization.
            vol_mean20_prev = vol.rolling(20, min_periods=10).mean().shift(1)
            vol_std20_prev = vol.rolling(20, min_periods=10).std(ddof=0).shift(1).replace(0, np.nan)
            vol_med20_prev = vol.rolling(20, min_periods=10).median().shift(1).replace(0, np.nan)
            vol_med63_prev = vol.rolling(63, min_periods=20).median().shift(1).replace(0, np.nan)
            dol_mean20_prev = dol.rolling(20, min_periods=10).mean().shift(1)
            dol_std20_prev = dol.rolling(20, min_periods=10).std(ddof=0).shift(1).replace(0, np.nan)
            rel20_s = vol / vol_med20_prev
            rel63_s = vol / vol_med63_prev
            zvol_s = (vol - vol_mean20_prev) / vol_std20_prev
            zdol_s = (dol - dol_mean20_prev) / dol_std20_prev
            p3_s = (rel20_s > 1.3).astype(float).rolling(3, min_periods=2).mean()
            live_rel20 = float(rel20_s.loc[last_idx]) if np.isfinite(rel20_s.loc[last_idx]) else np.nan
            live_rel63 = float(rel63_s.loc[last_idx]) if np.isfinite(rel63_s.loc[last_idx]) else np.nan
            live_z20 = float(zvol_s.loc[last_idx]) if np.isfinite(zvol_s.loc[last_idx]) else np.nan
            live_dz20 = float(zdol_s.loc[last_idx]) if np.isfinite(zdol_s.loc[last_idx]) else np.nan
            live_p3 = float(p3_s.loc[last_idx]) if np.isfinite(p3_s.loc[last_idx]) else np.nan

        live_bar_vol = float(pd.to_numeric(last_row.get("volume"), errors="coerce"))
        rows.append(
            {
                "issueSymbolIdentifier": str(ticker).upper().strip(),
                "live_relvol20": live_rel20,
                "live_relvol63": live_rel63,
                "live_zvol20": live_z20,
                "live_dollar_z20": live_dz20,
                "live_p3": live_p3,
                "live_volume": live_bar_vol if np.isfinite(live_bar_vol) else np.nan,
                "live_last_ts": pd.to_datetime(z.loc[last_idx, "ts"], errors="coerce"),
            }
        )

    if not rows:
        return pd.DataFrame(columns=cols)
    out = pd.DataFrame(rows)
    return out.drop_duplicates(subset=["issueSymbolIdentifier"], keep="last").reset_index(drop=True)


def _select_intraday_shortlist(universe: list[str], live_df: pd.DataFrame, p: Params) -> tuple[list[str], float]:
    if not universe:
        return [], 0.0
    if live_df is None or live_df.empty:
        return list(universe), 0.0

    d = live_df.copy()
    d["issueSymbolIdentifier"] = d["issueSymbolIdentifier"].astype(str).str.upper().str.strip()
    d = d[d["issueSymbolIdentifier"].isin(set(universe))].copy()
    if d.empty:
        return list(universe), 0.0

    coverage = float(len(d["issueSymbolIdentifier"].dropna().unique())) / float(max(1, len(universe)))
    if coverage < float(p.intraday_prefilter_min_coverage):
        return list(universe), coverage

    rel = pd.to_numeric(d.get("live_relvol20"), errors="coerce")
    zv = pd.to_numeric(d.get("live_zvol20"), errors="coerce")
    dz = pd.to_numeric(d.get("live_dollar_z20"), errors="coerce")
    d["live_prefilter_score"] = 0.50 * _n(zv.fillna(0.0)) + 0.35 * _l(rel.fillna(np.nan)).fillna(0.0) + 0.15 * _n(dz.fillna(0.0))

    cond = (
        rel.fillna(-999.0).ge(float(p.intraday_prefilter_relvol_min))
        | zv.fillna(-999.0).ge(float(p.intraday_prefilter_zvol_min))
    )
    by_cond = d.loc[cond, "issueSymbolIdentifier"].astype(str).tolist()
    top_n = max(200, int(p.intraday_prefilter_top_n))
    by_top = (
        d.sort_values("live_prefilter_score", ascending=False, kind="mergesort")
        .head(top_n)["issueSymbolIdentifier"]
        .astype(str)
        .tolist()
    )
    keep = []
    for t in by_cond + by_top:
        if t and (t not in keep):
            keep.append(t)

    if len(keep) < min(200, len(universe)):
        return list(universe), coverage
    if getattr(p, "manual_tickers", None):
        manual_set = {str(t).upper().strip() for t in p.manual_tickers if str(t).strip()}
        for t in universe:
            if t in manual_set and t not in keep:
                keep.append(t)
    return keep, coverage


def _apply_live_volume_overrides(scored_df: pd.DataFrame, live_df: pd.DataFrame, *, asof_ts: pd.Timestamp) -> pd.DataFrame:
    if scored_df is None or scored_df.empty or live_df is None or live_df.empty:
        return scored_df

    d = scored_df.merge(live_df, on="issueSymbolIdentifier", how="left")

    part_base = pd.to_numeric(d.get("part_score"), errors="coerce")
    live_rel20 = pd.to_numeric(d.get("live_relvol20"), errors="coerce")
    live_rel63 = pd.to_numeric(d.get("live_relvol63"), errors="coerce")
    live_z20 = pd.to_numeric(d.get("live_zvol20"), errors="coerce")
    live_dz20 = pd.to_numeric(d.get("live_dollar_z20"), errors="coerce")
    live_p3 = pd.to_numeric(d.get("live_p3"), errors="coerce").fillna(0.5)

    live_part = (
        0.35 * _n(live_z20.fillna(0.0))
        + 0.20 * _n(live_dz20.fillna(0.0))
        + 0.25 * _l(live_rel20.fillna(np.nan)).fillna(0.0)
        + 0.05 * _l(live_rel63.fillna(np.nan)).fillna(0.0)
        + 0.15 * (2.0 * live_p3 - 1.0)
    )
    live_ts = pd.to_datetime(d.get("live_last_ts"), errors="coerce")
    fresh_cutoff = pd.to_datetime(asof_ts, errors="coerce") - pd.Timedelta(minutes=90)
    fresh_live = live_ts.notna() & (live_ts.dt.normalize() == pd.to_datetime(asof_ts, errors="coerce").normalize()) & (live_ts >= fresh_cutoff)
    has_live = (live_rel20.notna() | live_z20.notna() | live_dz20.notna()) & fresh_live
    blended_part = np.where(has_live, (0.60 * part_base) + (0.40 * live_part), part_base)
    blended_part = pd.to_numeric(pd.Series(blended_part, index=d.index), errors="coerce")
    delta_part = blended_part - part_base

    d["part_score"] = blended_part
    d["part_slope"] = pd.to_numeric(d.get("part_slope"), errors="coerce").fillna(0.0) + delta_part.fillna(0.0) * 0.20
    d["rv_long_raw"] = pd.to_numeric(d.get("rv_long_raw"), errors="coerce").fillna(0.0) + delta_part.fillna(0.0) * 0.35
    d["rv_short_raw"] = pd.to_numeric(d.get("rv_short_raw"), errors="coerce").fillna(0.0) + delta_part.fillna(0.0) * 0.35

    for src, dst in [
        ("live_relvol20", "relvol20"),
        ("live_relvol63", "relvol63"),
        ("live_zvol20", "zvol20"),
        ("live_dollar_z20", "dollar_z20"),
        ("live_p3", "p3"),
        ("live_volume", "volume"),
    ]:
        s = pd.to_numeric(d.get(src), errors="coerce")
        if dst not in d.columns:
            d[dst] = np.nan
        old = pd.to_numeric(d.get(dst), errors="coerce")
        d[dst] = np.where(np.isfinite(s), s, old)

    return d


def _compute_weekly_part(d: pd.DataFrame) -> pd.DataFrame:
    wk = (
        d.set_index("date")
        .resample("W-FRI")
        .agg(volume=("volume", "sum"))
        .dropna()
        .reset_index()
    )
    if wk.empty:
        return wk

    wk["week_vol_mean12_prev"] = wk["volume"].rolling(12).mean().shift(1)
    wk["week_vol_std12_prev"] = wk["volume"].rolling(12).std(ddof=0).shift(1).replace(0, np.nan)
    wk["week_rel_vol12"] = wk["volume"] / wk["week_vol_mean12_prev"].replace(0, np.nan)
    wk["week_z12"] = (wk["volume"] - wk["week_vol_mean12_prev"]) / wk["week_vol_std12_prev"]
    wk["wp4"] = (wk["week_rel_vol12"] > 1.2).astype(float).rolling(4).mean()
    wk["weekly_part"] = 0.60 * _n(wk["week_z12"]) + 0.40 * (2.0 * wk["wp4"].fillna(0.5) - 1.0)
    return wk


def _compute_ats_adj(
    tickers: list[str],
    asof_date: pd.Timestamp,
    tier_mode: str,
    *,
    ats_mode: str = "best",
    ats_cap: float = 0.18,
    ats_min_history: int = 6,
    ats_conf_k: int = 10,
) -> pd.DataFrame:
    out = pd.DataFrame(
        {
            "issueSymbolIdentifier": tickers,
            "ats_adj": 0.0,
            "ats_weekly_shares": np.nan,
            "z_score": np.nan,
            "percentile": np.nan,
            "hist_mean": np.nan,
            "hist_std": np.nan,
            "ats_conf": np.nan,
            "ats_tier_used": "",
        }
    )
    if query_postgres_df is None or not tickers:
        return out

    params: list[object] = [tickers, asof_date.date(), asof_date.date(), asof_date.date()]
    q = """
        SELECT week::date AS week,
               tier::text AS tier,
               issuesymbolidentifier AS ticker,
               SUM(totalweeklysharequantity)::double precision AS shares
        FROM public.ats_weekly
        WHERE issuesymbolidentifier = ANY(%s)
          AND week <= %s
          AND week >= %s::date - INTERVAL '210 days'
          AND pulled_at::date <= %s
          AND tier IN ('T1', 'T2')
        GROUP BY week, issuesymbolidentifier
               , tier
        ORDER BY issuesymbolidentifier, week
    """

    try:
        raw = query_postgres_df(q, params=params)
    except Exception:
        return out

    if raw is None or raw.empty:
        return out

    rows: list[dict[str, object]] = []
    ats_mode_u = str(ats_mode or "best").strip().lower()
    tier_mode_u = str(tier_mode or "").strip().upper()
    conf_denom = max(1, int(ats_conf_k))

    for ticker, g_sym in raw.groupby("ticker", sort=False):
        tier_rows: list[dict[str, object]] = []
        for tier, g_t in g_sym.groupby("tier", sort=False):
            s = pd.to_numeric(g_t["shares"], errors="coerce").dropna().astype(float)
            if s.empty:
                continue
            latest = float(s.iloc[-1])
            hist = s.iloc[:-1].tail(12)
            n_hist = int(len(hist))

            if n_hist >= int(ats_min_history):
                hmean = float(hist.mean())
                hstd = float(hist.std(ddof=0))
                if not np.isfinite(hstd) or hstd <= 0:
                    z = 0.0
                else:
                    z = float((latest - hmean) / hstd)
                pct = float((hist <= latest).mean())
            else:
                hmean = float(hist.mean()) if n_hist else np.nan
                hstd = float(hist.std(ddof=0)) if n_hist else np.nan
                z = np.nan
                pct = np.nan

            # Reliability confidence from history depth, [0,1].
            conf = float(np.clip(n_hist / conf_denom, 0.0, 1.0))
            z_norm = float(_clip((0.0 if not np.isfinite(z) else (z / 3.0)), -1.0, 1.0))
            pct_norm = float((2.0 * pct - 1.0)) if np.isfinite(pct) else 0.0
            ats_norm = (0.7 * z_norm) + (0.3 * pct_norm)
            ats_norm_conf = float(ats_norm * conf)

            tier_rows.append(
                {
                    "tier": str(tier).upper().strip(),
                    "latest": latest,
                    "hmean": hmean,
                    "hstd": hstd,
                    "z": z,
                    "pct": pct,
                    "conf": conf,
                    "ats_norm": ats_norm,
                    "ats_norm_conf": ats_norm_conf,
                }
            )

        if not tier_rows:
            continue

        chosen: dict[str, object] | None = None
        if ats_mode_u == "tier" and tier_mode_u in {"T1", "T2"}:
            for tr in tier_rows:
                if tr["tier"] == tier_mode_u:
                    chosen = tr
                    break
            # Fall back to strongest available if requested tier missing.
            if chosen is None:
                chosen = max(tier_rows, key=lambda x: abs(float(x["ats_norm_conf"])))
        elif ats_mode_u == "combined":
            w = np.array([float(r["conf"]) for r in tier_rows], dtype=float)
            n = np.array([float(r["ats_norm"]) for r in tier_rows], dtype=float)
            if np.isfinite(w).any() and float(w.sum()) > 0:
                combined_norm = float(np.dot(w, n) / w.sum())
            else:
                combined_norm = float(np.nanmean(n)) if len(n) else 0.0
            combined_conf = float(np.clip(np.nanmean(w), 0.0, 1.0)) if len(w) else 0.0
            chosen = {
                "tier": "COMBINED",
                "latest": float(np.nansum([float(r["latest"]) for r in tier_rows])),
                "hmean": float(np.nansum([float(r["hmean"]) for r in tier_rows if np.isfinite(float(r["hmean"]))])),
                "hstd": float(np.nanmean([float(r["hstd"]) for r in tier_rows])) if tier_rows else np.nan,
                "z": float(np.nanmean([float(r["z"]) for r in tier_rows])) if tier_rows else np.nan,
                "pct": float(np.nanmean([float(r["pct"]) for r in tier_rows])) if tier_rows else np.nan,
                "conf": combined_conf,
                "ats_norm": combined_norm,
                "ats_norm_conf": float(combined_norm * combined_conf),
            }
        else:
            # Default "best": pick whichever tier has strongest confidence-adjusted ATS impulse.
            chosen = max(tier_rows, key=lambda x: abs(float(x["ats_norm_conf"])))

        ats_adj = float(_clip(float(ats_cap) * float(chosen["ats_norm_conf"]), 0.0, float(ats_cap)))
        rows.append(
            {
                "issueSymbolIdentifier": _safe_symbol(ticker),
                "ats_adj": ats_adj,
                "ats_weekly_shares": float(chosen["latest"]),
                "z_score": float(chosen["z"]) if np.isfinite(float(chosen["z"])) else np.nan,
                "percentile": float(chosen["pct"]) if np.isfinite(float(chosen["pct"])) else np.nan,
                "hist_mean": float(chosen["hmean"]) if np.isfinite(float(chosen["hmean"])) else np.nan,
                "hist_std": float(chosen["hstd"]) if np.isfinite(float(chosen["hstd"])) else np.nan,
                "ats_conf": float(chosen["conf"]) if np.isfinite(float(chosen["conf"])) else np.nan,
                "ats_tier_used": str(chosen["tier"]),
            }
        )

    if not rows:
        return out

    ats = pd.DataFrame(rows)
    return out.drop(
        columns=[
            "ats_adj",
            "ats_weekly_shares",
            "z_score",
            "percentile",
            "hist_mean",
            "hist_std",
            "ats_conf",
            "ats_tier_used",
        ]
    ).merge(
        ats,
        on="issueSymbolIdentifier",
        how="left",
    ).fillna({"ats_adj": 0.0})


def _compute_market_cap(
    tickers: list[str],
    asof_date: pd.Timestamp,
) -> pd.DataFrame:
    out = pd.DataFrame(
        {
            "issueSymbolIdentifier": tickers,
            "market_cap": np.nan,
            "shares_outstanding": np.nan,
        }
    )
    if query_postgres_df is None or not tickers:
        return out

    raw = _load_market_cap_snapshot(tickers, asof_date)
    if raw is None or raw.empty:
        return out

    d = raw.copy()
    d["issueSymbolIdentifier"] = d["ticker"].astype(str).str.upper().str.strip()
    d["market_cap"] = pd.to_numeric(d.get("market_cap_raw"), errors="coerce")
    d["shares_outstanding"] = pd.to_numeric(d.get("shares_out_raw"), errors="coerce")
    d = d[["issueSymbolIdentifier", "market_cap", "shares_outstanding"]].drop_duplicates(
        subset=["issueSymbolIdentifier"], keep="last"
    )
    return out.drop(columns=["market_cap", "shares_outstanding"]).merge(
        d,
        on="issueSymbolIdentifier",
        how="left",
    )


def _score_one(ticker: str, g: pd.DataFrame, p: Params) -> dict[str, object] | None:
    d = g.sort_values("date").copy()
    try:
        last_dt = pd.to_datetime(d["date"], errors="coerce").max()
        if pd.notna(last_dt):
            bdays = int(np.busday_count(np.datetime64(pd.Timestamp(last_dt).date()), np.datetime64(pd.Timestamp(p.asof_date).date())))
            bdays = max(0, bdays)
            if bdays > int(p.max_stale_bdays):
                return None
    except Exception:
        pass

    if len(d) < p.min_history:
        return None

    close = pd.to_numeric(d["close"], errors="coerce")
    open_ = pd.to_numeric(d["open"], errors="coerce")
    high = pd.to_numeric(d["high"], errors="coerce")
    low = pd.to_numeric(d["low"], errors="coerce")
    vol = pd.to_numeric(d["volume"], errors="coerce")

    prev_close = close.shift(1)
    tr = pd.concat(
        [
            (high - low).abs(),
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)

    atr20 = tr.rolling(20, min_periods=10).mean()
    atr5 = tr.rolling(5, min_periods=3).mean()
    atr20_pct = atr20 / close.replace(0, np.nan)
    atr5_pct = atr5 / close.replace(0, np.nan)

    adv20_prev = vol.rolling(20, min_periods=10).mean().shift(1)
    adv63_prev = vol.rolling(63, min_periods=20).mean().shift(1)
    vol_std20_prev = vol.rolling(20, min_periods=10).std(ddof=0).shift(1).replace(0, np.nan)

    dollar = close * vol
    dollar_mean20_prev = dollar.rolling(20, min_periods=10).mean().shift(1)
    dollar_std20_prev = dollar.rolling(20, min_periods=10).std(ddof=0).shift(1).replace(0, np.nan)

    relvol20 = vol / adv20_prev.replace(0, np.nan)
    relvol63 = vol / adv63_prev.replace(0, np.nan)
    zvol20 = (vol - adv20_prev) / vol_std20_prev
    dollar_z20 = (dollar - dollar_mean20_prev) / dollar_std20_prev
    p3 = (relvol20 > 1.3).astype(float).rolling(3, min_periods=2).mean()

    daily_part = (
        0.30 * _n(zvol20)
        + 0.20 * _n(dollar_z20)
        + 0.20 * _l(relvol20)
        + 0.10 * _l(relvol63)
        + 0.20 * (2.0 * p3.fillna(0.5) - 1.0)
    )

    wk = _compute_weekly_part(d[["date", "volume"]].copy())
    if not wk.empty:
        weekly_part = pd.merge_asof(
            d[["date"]].sort_values("date"),
            wk[["date", "weekly_part", "week_rel_vol12", "week_z12", "wp4"]].sort_values("date"),
            on="date",
            direction="backward",
        )
        weekly_part = weekly_part.set_index(d.index)
    else:
        weekly_part = pd.DataFrame(
            {
                "weekly_part": np.nan,
                "week_rel_vol12": np.nan,
                "week_z12": np.nan,
                "wp4": np.nan,
            },
            index=d.index,
        )

    part_raw = 0.75 * daily_part + 0.25 * weekly_part["weekly_part"].fillna(0.0)
    part = (0.70 * part_raw) + (0.20 * part_raw.shift(1)) + (0.10 * part_raw.shift(2))
    part_slope = part - part.shift(2)

    range_abs = (high - low).abs()
    close_loc = (close - low) / (range_abs + EPS)
    body_pct = (close - open_).abs() / (range_abs + EPS)

    trend_eff10 = (close - close.shift(10)).abs() / (close.diff().abs().rolling(10, min_periods=6).sum() + EPS)
    compression = (atr20_pct.shift(1) - atr5_pct.shift(1)) / (atr20_pct.shift(1) + EPS)
    vwap20 = (close * vol).rolling(20, min_periods=10).sum() / (vol.rolling(20, min_periods=10).sum() + EPS)

    ret1 = close.pct_change(1)
    ret2 = close.pct_change(2)
    ret3 = close.pct_change(3)
    ret5 = close.pct_change(5)

    ret_eff_up = _clip(ret3 / (atr20_pct * 3.0 + EPS), -1.0, 1.0)
    ret_eff_dn = _clip((-ret3) / (atr20_pct * 3.0 + EPS), -1.0, 1.0)

    higher_low = _clip((low - low.shift(2)) / (2.0 * atr20 + EPS), -1.0, 1.0)
    lower_high = _clip((high.shift(2) - high) / (2.0 * atr20 + EPS), -1.0, 1.0)

    vwap_hold_up = _clip((close - vwap20) / (1.5 * atr20 + EPS), -1.0, 1.0)
    vwap_hold_dn = _clip((vwap20 - close) / (1.5 * atr20 + EPS), -1.0, 1.0)

    s_struct_up = (
        0.20 * _clip(compression, -1.0, 1.0)
        + 0.20 * vwap_hold_up
        + 0.20 * _clip((2.0 * close_loc - 1.0), -1.0, 1.0)
        + 0.15 * higher_low
        + 0.15 * ret_eff_up
        + 0.10 * _clip((2.0 * body_pct - 1.0), -1.0, 1.0)
    )

    s_struct_dn = (
        0.20 * _clip(compression, -1.0, 1.0)
        + 0.20 * vwap_hold_dn
        + 0.20 * _clip((1.0 - 2.0 * close_loc), -1.0, 1.0)
        + 0.15 * lower_high
        + 0.15 * ret_eff_dn
        + 0.10 * _clip((2.0 * body_pct - 1.0), -1.0, 1.0)
    )

    upper_wick = (high - np.maximum(open_, close)) / (range_abs + EPS)
    lower_wick = (np.minimum(open_, close) - low) / (range_abs + EPS)
    gap_noise = _clip((open_ / prev_close.replace(0, np.nan) - 1.0).abs() / 0.05, 0.0, 1.0)

    sign_ret = np.sign(ret1.fillna(0.0))
    sign_flip = (sign_ret * sign_ret.shift(1) < 0).astype(float).rolling(3, min_periods=2).mean().fillna(0.0)
    range_disorder = _clip(((range_abs / (close + EPS)) / (atr20_pct + EPS) - 1.0), 0.0, 1.0)
    part_fragility = _clip((-part_slope / 0.20), 0.0, 1.0)

    noise_up = 0.30 * upper_wick.clip(0.0, 1.0) + 0.25 * gap_noise + 0.20 * sign_flip + 0.15 * range_disorder + 0.10 * part_fragility
    noise_dn = 0.30 * lower_wick.clip(0.0, 1.0) + 0.25 * gap_noise + 0.20 * sign_flip + 0.15 * range_disorder + 0.10 * part_fragility

    x1 = _clip((close - vwap20) / (2.5 * atr20 + EPS), 0.0, 1.0)
    x2 = _clip(ret2.clip(lower=0.0) / (2.5 * atr20_pct + EPS), 0.0, 1.0)
    x3 = _clip(relvol20 / 3.0, 0.0, 1.0)
    x4 = _clip((upper_wick - 0.35) / 0.40, 0.0, 1.0)

    y1 = _clip((vwap20 - close) / (2.5 * atr20 + EPS), 0.0, 1.0)
    y2 = _clip((-ret2).clip(lower=0.0) / (2.5 * atr20_pct + EPS), 0.0, 1.0)
    y3 = _clip(relvol20 / 3.0, 0.0, 1.0)
    y4 = _clip((lower_wick - 0.35) / 0.40, 0.0, 1.0)

    ext_soft_up = 0.35 * x1 + 0.25 * x2 + 0.25 * x3 + 0.15 * x4
    ext_hard_up = pd.Series(np.maximum.reduce([x1.values, x2.values, (0.8 * x3).values, (0.8 * x4).values]), index=d.index)

    ext_soft_dn = 0.35 * y1 + 0.25 * y2 + 0.25 * y3 + 0.15 * y4
    ext_hard_dn = pd.Series(np.maximum.reduce([y1.values, y2.values, (0.8 * y3).values, (0.8 * y4).values]), index=d.index)

    rv_long = 0.50 * part + 0.40 * s_struct_up - 0.35 * noise_up - 0.50 * ext_soft_up
    rv_short = 0.50 * part + 0.40 * s_struct_dn - 0.35 * noise_dn - 0.50 * ext_soft_dn

    idx = d.index[-1]
    latest = {
        "issueSymbolIdentifier": ticker,
        "close": float(close.iloc[-1]),
        "volume": float(vol.iloc[-1]),
        "adv_usd20_prev": float((dollar_mean20_prev.iloc[-1]) if np.isfinite(dollar_mean20_prev.iloc[-1]) else np.nan),
        "atr20_pct": float((atr20_pct.iloc[-1]) if np.isfinite(atr20_pct.iloc[-1]) else np.nan),
        "relvol20": float((relvol20.iloc[-1]) if np.isfinite(relvol20.iloc[-1]) else np.nan),
        "relvol63": float((relvol63.iloc[-1]) if np.isfinite(relvol63.iloc[-1]) else np.nan),
        "zvol20": float((zvol20.iloc[-1]) if np.isfinite(zvol20.iloc[-1]) else np.nan),
        "dollar_z20": float((dollar_z20.iloc[-1]) if np.isfinite(dollar_z20.iloc[-1]) else np.nan),
        "p3": float((p3.iloc[-1]) if np.isfinite(p3.iloc[-1]) else np.nan),
        "week_rel_vol12": float((weekly_part["week_rel_vol12"].iloc[-1]) if np.isfinite(weekly_part["week_rel_vol12"].iloc[-1]) else np.nan),
        "week_z12": float((weekly_part["week_z12"].iloc[-1]) if np.isfinite(weekly_part["week_z12"].iloc[-1]) else np.nan),
        "wp4": float((weekly_part["wp4"].iloc[-1]) if np.isfinite(weekly_part["wp4"].iloc[-1]) else np.nan),
        "part_score": float((part.iloc[-1]) if np.isfinite(part.iloc[-1]) else np.nan),
        "part_slope": float((part_slope.iloc[-1]) if np.isfinite(part_slope.iloc[-1]) else np.nan),
        "s_struct_up": float((s_struct_up.iloc[-1]) if np.isfinite(s_struct_up.iloc[-1]) else np.nan),
        "s_struct_dn": float((s_struct_dn.iloc[-1]) if np.isfinite(s_struct_dn.iloc[-1]) else np.nan),
        "noise_up": float((noise_up.iloc[-1]) if np.isfinite(noise_up.iloc[-1]) else np.nan),
        "noise_dn": float((noise_dn.iloc[-1]) if np.isfinite(noise_dn.iloc[-1]) else np.nan),
        "ext_soft_up": float((ext_soft_up.iloc[-1]) if np.isfinite(ext_soft_up.iloc[-1]) else np.nan),
        "ext_soft_dn": float((ext_soft_dn.iloc[-1]) if np.isfinite(ext_soft_dn.iloc[-1]) else np.nan),
        "ext_hard_up": float((ext_hard_up.iloc[-1]) if np.isfinite(ext_hard_up.iloc[-1]) else np.nan),
        "ext_hard_dn": float((ext_hard_dn.iloc[-1]) if np.isfinite(ext_hard_dn.iloc[-1]) else np.nan),
        "rv_long_raw": float((rv_long.iloc[-1]) if np.isfinite(rv_long.iloc[-1]) else np.nan),
        "rv_short_raw": float((rv_short.iloc[-1]) if np.isfinite(rv_short.iloc[-1]) else np.nan),
        "ret3": float((ret3.iloc[-1]) if np.isfinite(ret3.iloc[-1]) else np.nan),
        "ret5": float((ret5.iloc[-1]) if np.isfinite(ret5.iloc[-1]) else np.nan),
        "near_20d_high": int(bool(close.iloc[-1] >= (close.rolling(20, min_periods=10).max().iloc[-1] * 0.98))),
        "near_20d_low": int(bool(close.iloc[-1] <= (close.rolling(20, min_periods=10).min().iloc[-1] * 1.02))),
    }

    return latest


def _classify(df: pd.DataFrame, p: Params) -> pd.DataFrame:
    if df.empty:
        return df

    d = df.copy()
    d["ats_adj"] = pd.to_numeric(d.get("ats_adj"), errors="coerce").fillna(0.0)
    d["rv_long"] = pd.to_numeric(d["rv_long_raw"], errors="coerce") + d["ats_adj"]
    d["rv_short"] = pd.to_numeric(d["rv_short_raw"], errors="coerce") + d["ats_adj"]

    d["long_valid_state"] = (
        (d["part_score"] >= 0.15)
        & (d["s_struct_up"] >= 0.00)
        & (d["noise_up"] <= 0.75)
        & (d["ext_hard_up"] < 0.75)
        & (d["part_slope"] >= -0.25)
    )
    d["short_valid_state"] = (
        (d["part_score"] >= 0.15)
        & (d["s_struct_dn"] >= 0.00)
        & (d["noise_dn"] <= 0.75)
        & (d["ext_hard_dn"] < 0.75)
        & (d["part_slope"] >= -0.25)
    )

    d["long_pass"] = (
        (d["rv_long"] >= p.pass_threshold)
        & (d["ext_soft_up"] < 0.65)
        & (d["noise_up"] < 0.75)
        & d["long_valid_state"]
    )
    d["short_pass"] = (
        (d["rv_short"] >= p.pass_threshold)
        & (d["ext_soft_dn"] < 0.65)
        & (d["noise_dn"] < 0.75)
        & d["short_valid_state"]
    )

    d["long_watch"] = (
        (d["rv_long"] >= p.watch_threshold)
        & (d["rv_long"] < p.pass_threshold)
        & (d["ext_hard_up"] < 0.75)
        & (d["noise_up"] <= 0.85)
    )
    d["short_watch"] = (
        (d["rv_short"] >= p.watch_threshold)
        & (d["rv_short"] < p.pass_threshold)
        & (d["ext_hard_dn"] < 0.75)
        & (d["noise_dn"] <= 0.85)
    )

    d["direction_bias"] = np.where(d["rv_long"] >= d["rv_short"], "LONG", "SHORT")
    d["rv_score"] = np.where(d["direction_bias"].eq("LONG"), d["rv_long"], d["rv_short"])

    state = []
    for _, r in d.iterrows():
        if bool(r["ext_hard_up"] >= 0.75) and bool(r["direction_bias"] == "LONG"):
            state.append("EXTENDED_UP")
            continue
        if bool(r["ext_hard_dn"] >= 0.75) and bool(r["direction_bias"] == "SHORT"):
            state.append("EXTENDED_DN")
            continue

        if bool(r["long_pass"]) and (r["rv_long"] >= r["rv_short"]):
            if (r["ret3"] > 0.08) or bool(r["near_20d_high"]):
                state.append("EXPANSION_UP")
            else:
                state.append("ACCUMULATION_UP")
            continue

        if bool(r["short_pass"]) and (r["rv_short"] > r["rv_long"]):
            if (r["ret3"] < -0.08) or bool(r["near_20d_low"]):
                state.append("EXPANSION_DN")
            else:
                state.append("DISTRIBUTION_DN")
            continue

        if bool(r["long_watch"]) or bool(r["short_watch"]):
            state.append("WATCH")
        else:
            state.append("REJECT")

    d["flow_state"] = state

    if "market_cap" not in d.columns:
        d["market_cap"] = np.nan
    if "shares_outstanding" not in d.columns:
        d["shares_outstanding"] = np.nan
    d["market_cap_eff"] = pd.to_numeric(d["market_cap"], errors="coerce")
    d["shares_outstanding"] = pd.to_numeric(d["shares_outstanding"], errors="coerce")
    missing_mc = ~np.isfinite(d["market_cap_eff"])
    if missing_mc.any():
        d.loc[missing_mc, "market_cap_eff"] = (
            pd.to_numeric(d.loc[missing_mc, "close"], errors="coerce")
            * pd.to_numeric(d.loc[missing_mc, "shares_outstanding"], errors="coerce")
        )

    mc_ok = pd.Series(True, index=d.index)
    if float(p.min_market_cap) > 0:
        mc = pd.to_numeric(d["market_cap_eff"], errors="coerce")
        if bool(p.strict_market_cap):
            mc_ok = mc >= float(p.min_market_cap)
        else:
            mc_ok = (~np.isfinite(mc)) | (mc >= float(p.min_market_cap))

    d["tradable_floor"] = (
        (d["close"] >= p.min_price)
        & (d["adv_usd20_prev"] >= p.min_adv_usd)
        & d["atr20_pct"].between(p.min_atr_pct, p.max_atr_pct, inclusive="both")
        & mc_ok
    )

    keep_states = {"ACCUMULATION_UP", "EXPANSION_UP", "DISTRIBUTION_DN", "EXPANSION_DN"}
    if p.include_watch:
        keep_states.add("WATCH")

    d["step1_pass"] = d["flow_state"].isin(keep_states) & d["tradable_floor"]
    d = d[d["step1_pass"]].copy()
    if d.empty:
        return d

    d = d.sort_values(["rv_score", "part_score", "adv_usd20_prev"], ascending=[False, False, False])
    d["rank"] = np.arange(1, len(d) + 1)
    d = d.head(int(p.max_candidates)).copy()
    return d


def _build_output(scored: pd.DataFrame, p: Params) -> pd.DataFrame:
    if scored.empty:
        return pd.DataFrame(
            columns=[
                "week",
                "issueSymbolIdentifier",
                "ats_weekly_shares",
                "ats_weekly_trades",
                "avg_trade_size",
                "venue_count",
                "hist_mean",
                "hist_std_raw",
                "hist_std",
                "ats_conf",
                "ats_tier_used",
                "z_score",
                "percentile",
                "is_z_anomaly",
                "is_pct_anomaly",
                "insti_score",
                "signal_strength",
                "rv_score",
                "rv_long",
                "rv_short",
                "flow_state",
                "direction_bias",
                "part_score",
                "part_slope",
                "adv_usd20_prev",
                "market_cap",
                "atr20_pct",
                "relvol20",
                "relvol63",
                "week_rel_vol12",
                "week_z12",
                "wp4",
                "close",
                "volume",
                "rank",
            ]
        )

    out = scored.copy()
    out["week"] = p.asof_date.strftime("%Y-%m-%d")
    out["ats_weekly_trades"] = np.nan
    out["avg_trade_size"] = np.nan
    out["venue_count"] = np.nan
    out["hist_std_raw"] = out["hist_std"]
    out["is_z_anomaly"] = pd.to_numeric(out["z_score"], errors="coerce").fillna(-999.0) >= 2.0
    out["is_pct_anomaly"] = pd.to_numeric(out["percentile"], errors="coerce").fillna(-999.0) >= 0.90
    out["insti_score"] = out["rv_score"]
    out["signal_strength"] = out["rv_score"]

    cols = [
        "week",
        "issueSymbolIdentifier",
        "ats_weekly_shares",
        "ats_weekly_trades",
        "avg_trade_size",
        "venue_count",
        "hist_mean",
        "hist_std_raw",
        "hist_std",
        "ats_conf",
        "ats_tier_used",
        "z_score",
        "percentile",
        "is_z_anomaly",
        "is_pct_anomaly",
        "insti_score",
        "signal_strength",
        "rv_score",
        "rv_long",
        "rv_short",
        "flow_state",
        "direction_bias",
        "part_score",
        "part_slope",
        "adv_usd20_prev",
        "market_cap",
        "atr20_pct",
        "relvol20",
        "relvol63",
        "week_rel_vol12",
        "week_z12",
        "wp4",
        "close",
        "volume",
        "rank",
    ]
    return out[cols].reset_index(drop=True)


def _parse_source_order(raw: str) -> list[str]:
    parts = [x.strip().lower() for x in str(raw).split(",") if x.strip()]
    allowed = [x for x in parts if x in {"cache", "db", "vendor"}]
    if not allowed:
        return ["cache", "db", "vendor"]
    return allowed


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Step1 live flow (RV) universe builder")
    ap.add_argument("--out-dir", type=str, required=True)
    ap.add_argument("--tier-mode", type=str, default="T1", choices=["T1", "T2"])
    ap.add_argument("--asof-date", type=str, default=None)
    ap.add_argument("--latest-week", type=str, default=None, help="Alias for --asof-date (for run_all compatibility)")
    ap.add_argument("--universe-file", type=str, default=None)
    ap.add_argument("--manual-tickers-file", type=str, default=None, help="Optional ticker list file (one per line or comma-separated). Always included in Step1 universe.")
    ap.add_argument("--max-universe", type=int, default=3000)
    ap.add_argument("--lookback-bdays", type=int, default=130)
    ap.add_argument("--min-history", type=int, default=80)
    ap.add_argument("--provider", type=str, default="alphavantage")
    ap.add_argument("--source-order", type=str, default="cache,db,vendor", help="comma list: cache,db,vendor")
    ap.add_argument(
        "--feature-source",
        type=str,
        default="daily",
        choices=["daily", "intraday"],
        help="Volume-feature source for Step1 RV scoring.",
    )
    ap.add_argument("--intraday-lookback-days", type=int, default=20, help="Lookback window for intraday live-volume metrics.")
    ap.add_argument("--intraday-interval", type=str, default="15m", help="Intraday interval for live-volume metrics.")
    ap.add_argument("--intraday-prefilter-top-n", type=int, default=1200, help="When feature-source=intraday, shortlist top-N by intraday flow before daily scoring.")
    ap.add_argument("--intraday-prefilter-relvol-min", type=float, default=1.10, help="When feature-source=intraday, keep tickers at/above this live relvol20.")
    ap.add_argument("--intraday-prefilter-zvol-min", type=float, default=0.25, help="When feature-source=intraday, keep tickers at/above this live zvol20.")
    ap.add_argument("--intraday-prefilter-min-coverage", type=float, default=0.20, help="Minimum live intraday coverage ratio required to activate shortlist prefilter.")
    ap.add_argument("--intraday-hard-min-coverage", type=float, default=0.00, help="Live intraday coverage threshold for low-coverage handling.")
    ap.add_argument(
        "--intraday-low-coverage-mode",
        type=str,
        default="fallback_daily",
        choices=["fallback_daily", "empty"],
        help="When live coverage < intraday-hard-min-coverage: fallback_daily (continue using daily universe) or empty (emit empty candidates).",
    )
    ap.add_argument("--intraday-retry-source-order", type=str, default="", help="Optional source order for bounded intraday retry probe when live coverage is too low (example: vendor,db,cache).")
    ap.add_argument("--intraday-retry-probe-top-n", type=int, default=250, help="Bounded ticker count for intraday retry probe.")
    ap.add_argument("--max-candidates", type=int, default=350)
    ap.add_argument("--min-price", type=float, default=2.0)
    ap.add_argument("--min-adv-usd", type=float, default=1500000)
    ap.add_argument("--min-market-cap", type=float, default=0.0)
    ap.add_argument("--strict-market-cap", type=int, default=0, choices=[0, 1], help="If 1, require known market cap >= min-market-cap. If 0, unknown market cap rows are allowed.")
    ap.add_argument("--min-atr-pct", type=float, default=0.012)
    ap.add_argument("--max-atr-pct", type=float, default=0.18)
    ap.add_argument("--pass-threshold", type=float, default=0.12)
    ap.add_argument("--watch-threshold", type=float, default=-0.05)
    ap.add_argument("--include-watch", type=int, default=1)
    ap.add_argument("--workers", type=int, default=1, help="Parallel workers for per-ticker scoring.")
    ap.add_argument("--max-stale-bdays", type=int, default=3, help="Drop ticker if latest OHLCV bar is older than this many business days vs as-of.")
    ap.add_argument("--ats-mode", type=str, default="best", choices=["tier", "best", "combined"], help="ATS blend mode: tier-only, strongest tier (best), or confidence-weighted combined.")
    ap.add_argument("--ats-cap", type=float, default=0.18, help="Max absolute ATS additive adjustment to RV score.")
    ap.add_argument("--ats-min-history", type=int, default=6, help="Minimum ATS history weeks before z/pct are considered reliable.")
    ap.add_argument("--ats-conf-k", type=int, default=10, help="History depth scale for ATS confidence; conf=min(1,n_hist/k).")
    ap.add_argument("--verbose", action="store_true")
    return ap.parse_args()


def _tier_defaults(args: argparse.Namespace) -> None:
    t = str(args.tier_mode).upper()
    if t == "T1":
        if float(args.min_price) == 2.0:
            args.min_price = 2.0
        if float(args.min_adv_usd) == 1500000:
            args.min_adv_usd = 2500000
        if int(args.max_candidates) == 350:
            args.max_candidates = 300
    else:
        if float(args.min_price) == 2.0:
            args.min_price = 1.0
        if float(args.min_adv_usd) == 1500000:
            args.min_adv_usd = 1000000
        if int(args.max_candidates) == 350:
            args.max_candidates = 500


def main() -> int:
    args = parse_args()
    _tier_defaults(args)

    asof_raw = args.asof_date or args.latest_week
    if asof_raw is None:
        asof = pd.Timestamp.today(tz=None).normalize()
    else:
        asof = pd.to_datetime(asof_raw, errors="coerce")
        if pd.isna(asof):
            raise ValueError(f"Invalid as-of date: {asof_raw!r}")
        asof = asof.normalize()

    p = Params(
        out_dir=Path(args.out_dir).expanduser().resolve(),
        asof_date=asof,
        tier_mode=str(args.tier_mode).upper(),
        lookback_bdays=max(80, int(args.lookback_bdays)),
        min_history=max(40, int(args.min_history)),
        min_price=float(args.min_price),
        min_adv_usd=float(args.min_adv_usd),
        min_market_cap=float(args.min_market_cap),
        strict_market_cap=bool(int(args.strict_market_cap)),
        min_atr_pct=float(args.min_atr_pct),
        max_atr_pct=float(args.max_atr_pct),
        pass_threshold=float(args.pass_threshold),
        watch_threshold=float(args.watch_threshold),
        max_candidates=max(20, int(args.max_candidates)),
        max_universe=max(100, int(args.max_universe)),
        include_watch=bool(int(args.include_watch)),
        provider=str(args.provider).strip().lower(),
        source_order=_parse_source_order(args.source_order),
        universe_file=(Path(args.universe_file).expanduser().resolve() if str(args.universe_file or "").strip() else None),
        manual_tickers_file=(Path(args.manual_tickers_file).expanduser().resolve() if str(args.manual_tickers_file or "").strip() else None),
        manual_tickers=[],
        workers=max(1, int(args.workers)),
        max_stale_bdays=max(0, int(args.max_stale_bdays)),
        ats_mode=str(args.ats_mode).strip().lower(),
        ats_cap=float(args.ats_cap),
        ats_min_history=max(1, int(args.ats_min_history)),
        ats_conf_k=max(1, int(args.ats_conf_k)),
        feature_source=str(args.feature_source).strip().lower(),
        intraday_lookback_days=max(7, int(args.intraday_lookback_days)),
        intraday_interval=str(args.intraday_interval).strip().lower(),
        intraday_prefilter_top_n=max(200, int(args.intraday_prefilter_top_n)),
        intraday_prefilter_relvol_min=float(args.intraday_prefilter_relvol_min),
        intraday_prefilter_zvol_min=float(args.intraday_prefilter_zvol_min),
        intraday_prefilter_min_coverage=float(args.intraday_prefilter_min_coverage),
        intraday_hard_min_coverage=float(args.intraday_hard_min_coverage),
        intraday_low_coverage_mode=str(args.intraday_low_coverage_mode).strip().lower(),
        intraday_retry_source_order=str(args.intraday_retry_source_order).strip().lower(),
        intraday_retry_probe_top_n=max(50, int(args.intraday_retry_probe_top_n)),
    )

    p.out_dir.mkdir(parents=True, exist_ok=True)
    if p.manual_tickers_file is not None and p.manual_tickers_file.exists():
        p.manual_tickers = _read_universe_file(p.manual_tickers_file)
    else:
        p.manual_tickers = []

    universe = _load_universe(p)
    universe, pre_stats = _prefilter_universe_by_price_mcap(universe, p)
    if args.verbose:
        print(
            f"[step1-rv] asof={p.asof_date.date()} tier={p.tier_mode} universe={len(universe)} "
            f"source_order={','.join(p.source_order)} feature_source={p.feature_source}"
        )
        if p.manual_tickers_file is not None:
            print(
                f"[step1-rv] manual_tickers_file={p.manual_tickers_file} "
                f"manual_count={len(p.manual_tickers)}"
            )
        if pre_stats["input"] > 0 and (
            pre_stats["input"] != pre_stats["kept"]
            or float(p.min_price) > 0
            or float(p.min_market_cap) > 0
        ):
            print(
                f"[step1-rv] prefilter price/mcap: input={pre_stats['input']} kept={pre_stats['kept']} "
                f"dropped_price={pre_stats['dropped_price']} dropped_mcap={pre_stats['dropped_mcap']} "
                f"dropped_both={pre_stats['dropped_both']}"
            )

    live_feats_universe = pd.DataFrame()
    universe_for_daily = list(universe)
    if p.feature_source == "intraday":
        live_feats_universe = _load_intraday_volume_features(universe, p)
        universe_for_daily, live_cov = _select_intraday_shortlist(universe, live_feats_universe, p)
        if args.verbose:
            n_live_u = int(live_feats_universe["issueSymbolIdentifier"].nunique()) if not live_feats_universe.empty else 0
            print(
                f"[step1-rv] live coverage={n_live_u}/{len(universe)} ({live_cov:.1%}); "
                f"daily-universe={len(universe_for_daily)}"
            )
        retry_trigger_cov = max(float(p.intraday_prefilter_min_coverage), float(p.intraday_hard_min_coverage))
        if (
            p.intraday_retry_source_order
            and float(live_cov) < float(retry_trigger_cov)
            and "vendor" in p.intraday_retry_source_order
        ):
            probe_n = min(len(universe), int(p.intraday_retry_probe_top_n))
            probe_universe = list(universe)[:probe_n]
            retry_live = _load_intraday_volume_features(
                probe_universe,
                p,
                source_order_override=p.intraday_retry_source_order,
            )
            if not retry_live.empty:
                if live_feats_universe.empty:
                    live_feats_universe = retry_live.copy()
                else:
                    live_feats_universe = pd.concat([live_feats_universe, retry_live], ignore_index=True)
                    live_feats_universe = live_feats_universe.drop_duplicates(
                        subset=["issueSymbolIdentifier"], keep="last"
                    ).reset_index(drop=True)
                universe_for_daily, live_cov = _select_intraday_shortlist(universe, live_feats_universe, p)
            if args.verbose:
                n_live_retry = int(live_feats_universe["issueSymbolIdentifier"].nunique()) if not live_feats_universe.empty else 0
                print(
                    f"[step1-rv] retry probe source_order={p.intraday_retry_source_order} "
                    f"probe={probe_n} coverage={n_live_retry}/{len(universe)} ({live_cov:.1%}); "
                    f"daily-universe={len(universe_for_daily)}"
                )
        if float(p.intraday_hard_min_coverage) > 0.0 and float(live_cov) < float(p.intraday_hard_min_coverage):
            mode = str(getattr(p, "intraday_low_coverage_mode", "fallback_daily")).strip().lower()
            today_norm = pd.Timestamp.today(tz=None).normalize()
            if mode == "empty" and p.asof_date.normalize() < today_norm:
                mode = "fallback_daily"
                if args.verbose:
                    print(
                        f"[step1-rv] historical asof override: asof={p.asof_date.date()} < today={today_norm.date()} "
                        "-> forcing fallback_daily despite low live coverage."
                    )
            if mode == "empty":
                if args.verbose:
                    print(
                        f"[step1-rv] hard coverage guard hit: live_cov={live_cov:.1%} "
                        f"< hard_min={float(p.intraday_hard_min_coverage):.1%}; mode=empty -> emitting empty candidates."
                    )
                candidates = _build_output(pd.DataFrame(), p)
                date_s = p.asof_date.strftime("%Y-%m-%d")
                c_path = p.out_dir / f"step1_candidates_{date_s}_{p.tier_mode}.csv"
                h_path = p.out_dir / f"step1_weekly_agg_history_{p.tier_mode}.csv"
                hs_path = p.out_dir / "../archive/ats_snapshots"
                hs_path.mkdir(parents=True, exist_ok=True)
                hs_file = hs_path / f"step1_weekly_agg_history_{date_s}_{p.tier_mode}.csv"
                candidates.to_csv(c_path, index=False)
                candidates.to_csv(h_path, index=False)
                candidates.to_csv(hs_file, index=False)
                print(f"Wrote candidates: {c_path}")
                print(f"Wrote history:    {h_path}")
                print(f"Wrote snapshot:   {hs_file}")
                print("Candidates count: 0")
                return 0
            # fallback_daily: keep running with full universe scored from daily OHLCV.
            universe_for_daily = list(universe)
            if args.verbose:
                print(
                    f"[step1-rv] hard coverage guard hit: live_cov={live_cov:.1%} "
                    f"< hard_min={float(p.intraday_hard_min_coverage):.1%}; "
                    "mode=fallback_daily -> continuing with full daily universe."
                )

    ohlcv = _load_ohlcv(universe_for_daily, p)
    if ohlcv.empty:
        candidates = _build_output(pd.DataFrame(), p)
        date_s = p.asof_date.strftime("%Y-%m-%d")
        c_path = p.out_dir / f"step1_candidates_{date_s}_{p.tier_mode}.csv"
        h_path = p.out_dir / f"step1_weekly_agg_history_{p.tier_mode}.csv"
        hs_path = p.out_dir / "../archive/ats_snapshots"
        hs_path.mkdir(parents=True, exist_ok=True)
        hs_file = hs_path / f"step1_weekly_agg_history_{date_s}_{p.tier_mode}.csv"
        candidates.to_csv(c_path, index=False)
        candidates.to_csv(h_path, index=False)
        candidates.to_csv(hs_file, index=False)
        print(f"Wrote candidates: {c_path}")
        print(f"Wrote history:    {h_path}")
        print(f"Wrote snapshot:   {hs_file}")
        print("Candidates count: 0")
        return 0

    rows: list[dict[str, object]] = []
    grouped = list(ohlcv.groupby("ticker", sort=False))

    def _score_group(inp: tuple[str, pd.DataFrame]) -> dict[str, object] | None:
        tk, gf = inp
        return _score_one(tk, gf, p)

    if p.workers <= 1:
        for ticker, g in grouped:
            scored = _score_one(ticker, g, p)
            if scored is not None:
                rows.append(scored)
    else:
        with ThreadPoolExecutor(max_workers=p.workers) as ex:
            for scored in ex.map(_score_group, grouped):
                if scored is not None:
                    rows.append(scored)

    scored_df = pd.DataFrame(rows)
    if scored_df.empty:
        candidates = _build_output(pd.DataFrame(), p)
    else:
        ats = _compute_ats_adj(
            scored_df["issueSymbolIdentifier"].astype(str).tolist(),
            p.asof_date,
            p.tier_mode,
            ats_mode=p.ats_mode,
            ats_cap=p.ats_cap,
            ats_min_history=p.ats_min_history,
            ats_conf_k=p.ats_conf_k,
        )
        scored_df = scored_df.merge(ats, on="issueSymbolIdentifier", how="left")
        mcap = _compute_market_cap(
            scored_df["issueSymbolIdentifier"].astype(str).tolist(),
            p.asof_date,
        )
        scored_df = scored_df.merge(mcap, on="issueSymbolIdentifier", how="left")
        for c in ["ats_adj", "ats_weekly_shares", "z_score", "percentile", "hist_mean", "hist_std", "ats_conf", "ats_tier_used"]:
            if c not in scored_df.columns:
                if c == "ats_adj":
                    scored_df[c] = 0.0
                elif c == "ats_tier_used":
                    scored_df[c] = ""
                else:
                    scored_df[c] = np.nan
        for c in ["market_cap", "shares_outstanding"]:
            if c not in scored_df.columns:
                scored_df[c] = np.nan
        scored_df["ats_adj"] = pd.to_numeric(scored_df["ats_adj"], errors="coerce").fillna(0.0)
        scored_df["market_cap"] = pd.to_numeric(scored_df["market_cap"], errors="coerce")
        scored_df["shares_outstanding"] = pd.to_numeric(scored_df["shares_outstanding"], errors="coerce")

        if p.feature_source == "intraday":
            if live_feats_universe is not None and not live_feats_universe.empty:
                live_feats = live_feats_universe[
                    live_feats_universe["issueSymbolIdentifier"].astype(str).str.upper().str.strip().isin(
                        set(scored_df["issueSymbolIdentifier"].astype(str).str.upper().str.strip().tolist())
                    )
                ].copy()
            else:
                live_feats = _load_intraday_volume_features(
                    scored_df["issueSymbolIdentifier"].astype(str).str.upper().str.strip().tolist(),
                    p,
                )
            scored_df = _apply_live_volume_overrides(
                scored_df,
                live_feats,
                asof_ts=_asof_intraday_end_ts(p.asof_date),
            )
            if args.verbose:
                n_live = int(live_feats["issueSymbolIdentifier"].nunique()) if live_feats is not None and not live_feats.empty else 0
                print(f"[step1-rv] intraday live-volume overrides applied: {n_live}")

        filtered = _classify(scored_df, p)
        candidates = _build_output(filtered, p)

    date_s = p.asof_date.strftime("%Y-%m-%d")
    c_path = p.out_dir / f"step1_candidates_{date_s}_{p.tier_mode}.csv"
    h_path = p.out_dir / f"step1_weekly_agg_history_{p.tier_mode}.csv"
    hs_path = p.out_dir / "../archive/ats_snapshots"
    hs_path.mkdir(parents=True, exist_ok=True)
    hs_file = hs_path / f"step1_weekly_agg_history_{date_s}_{p.tier_mode}.csv"

    candidates.to_csv(c_path, index=False)
    candidates.to_csv(h_path, index=False)
    candidates.to_csv(hs_file, index=False)

    print(f"Wrote candidates: {c_path}")
    print(f"Wrote history:    {h_path}")
    print(f"Wrote snapshot:   {hs_file}")
    print(f"Candidates count: {len(candidates)}")

    if args.verbose and not candidates.empty:
        show = candidates[
            [
                "issueSymbolIdentifier",
                "flow_state",
                "direction_bias",
                "rv_score",
                "part_score",
                "relvol20",
                "adv_usd20_prev",
                "market_cap",
                "atr20_pct",
            ]
        ].head(15)
        print("[step1-rv] top candidates:")
        print(show.to_string(index=False))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
