from __future__ import annotations

import argparse
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
import requests
from io import StringIO

try:
    from pandas_datareader import data as pdr
except Exception:  # optional dependency
    pdr = None

try:
    import yfinance as yf
except Exception:  # optional dependency
    yf = None


@dataclass
class Params:
    in_csv: Path
    out_dir: Path
    lookback_days: int
    adv_window: int
    atr_window: int
    min_adv: float
    min_atr_pct: float
    max_atr_pct: float
    max_range_eff: float
    pause_sec: float
    latent_adv_mult: float
    vol_persist_window: int
    vol_persist_mult: float
    min_vol_persist: float
    capability_window: int
    min_capability: float


def stooq_symbol(us_ticker: str) -> str:
    # FINRA symbols are uppercase like BRK.B; Stooq uses dash for classes like BRK-B.US
    t = us_ticker.strip().upper()
    t = t.replace(".", "-")
    return f"{t}.US".lower()


def fetch_stooq_daily_csv(symbol: str, session: requests.Session) -> pd.DataFrame:
    """Fetch daily OHLCV from Stooq.

    If Stooq returns an HTML/rate-limit page or a non-standard payload, raise a ValueError
    with a short snippet for diagnosis. If pandas-datareader is installed, fall back to it.
    """
    url = f"https://stooq.com/q/d/l/?s={symbol}&i=d"
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36",
        "Accept": "text/csv,text/plain,*/*",
    }

    r = session.get(url, headers=headers, timeout=20)
    text = (r.text or "").strip()

    if r.status_code != 200:
        raise ValueError(f"HTTP {r.status_code} from Stooq")

    # Detect obvious HTML / bot-block pages
    if text[:1] == "<" or "<html" in text[:200].lower():
        snippet = text[:200].replace("\n", " ")
        raise ValueError(f"Stooq returned HTML (blocked/rate-limited). Snippet: {snippet}")

    # Parse CSV
    try:
        df = pd.read_csv(StringIO(text))
    except Exception as e:
        snippet = text[:200].replace("\n", " ")
        raise ValueError(f"CSV parse failed: {type(e).__name__}. Snippet: {snippet}")

    # Expected columns: Date, Open, High, Low, Close, Volume
    if "Date" not in df.columns:
        # Fallback if available
        if pdr is not None:
            try:
                d = pdr.DataReader(symbol, "stooq")
                d = d.reset_index()
                if "Date" in d.columns:
                    d["Date"] = pd.to_datetime(d["Date"])
                    d = d.sort_values("Date").reset_index(drop=True)
                    return d
            except Exception:
                pass

        snippet = text[:200].replace("\n", " ")
        raise ValueError(f"Unexpected Stooq response format. Snippet: {snippet}")

    df["Date"] = pd.to_datetime(df["Date"])
    df = df.sort_values("Date").reset_index(drop=True)
    return df


def fetch_yahoo_daily(symbol: str, period: str = "2y") -> pd.DataFrame:
    """Fetch daily OHLCV from Yahoo Finance via yfinance.

    Returns a DataFrame with columns: Date, Open, High, Low, Close, Volume.

    Notes:
    - yfinance can return MultiIndex columns in some versions.
    - the index name can be None (reset_index -> column named 'index').
    - columns can vary in casing; normalize defensively.
    """
    if yf is None:
        raise ValueError("yfinance not installed")

    t = symbol
    # Our pipeline uses stooq symbols like "aapl.us". Yahoo wants "AAPL".
    if t.endswith(".us"):
        t = t[:-3].upper()

    df = yf.download(
        tickers=t,
        period=period,
        interval="1d",
        auto_adjust=False,
        progress=False,
        threads=False,
    )
    if df is None or len(df) == 0:
        raise ValueError("Yahoo returned no data")

    # Some yfinance versions return MultiIndex columns: ("Open", "AAPL")
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = [c[0] for c in df.columns]

    df = df.reset_index()

    # Normalize the date column name
    if "Date" not in df.columns:
        if "Datetime" in df.columns:
            df = df.rename(columns={"Datetime": "Date"})
        elif "index" in df.columns:
            df = df.rename(columns={"index": "Date"})

    # Normalize OHLCV column names (case/space insensitive)
    rename_map: dict[str, str] = {}
    for c in list(df.columns):
        key = str(c).strip().lower().replace(" ", "")
        if key == "open":
            rename_map[c] = "Open"
        elif key == "high":
            rename_map[c] = "High"
        elif key == "low":
            rename_map[c] = "Low"
        elif key == "close":
            rename_map[c] = "Close"
        elif key == "volume":
            rename_map[c] = "Volume"

    if rename_map:
        df = df.rename(columns=rename_map)

    need = {"Date", "Open", "High", "Low", "Close", "Volume"}
    if not need.issubset(set(df.columns)):
        # Helpful error for debugging
        cols = ", ".join(map(str, df.columns))
        raise ValueError(f"Yahoo returned unexpected format. Columns: {cols}")

    df["Date"] = pd.to_datetime(df["Date"])
    df = df.sort_values("Date").reset_index(drop=True)
    return df[["Date", "Open", "High", "Low", "Close", "Volume"]]


def true_range(high, low, prev_close):
    return np.maximum(high - low, np.maximum(np.abs(high - prev_close), np.abs(low - prev_close)))


def compute_metrics(df: pd.DataFrame, adv_window: int, atr_window: int, capability_window: int, vol_persist_window: int, vol_persist_mult: float) -> dict:
    df = df.copy()
    df["prev_close"] = df["Close"].shift(1)
    df["tr"] = true_range(df["High"].values, df["Low"].values, df["prev_close"].values)
    df["atr"] = df["tr"].rolling(atr_window).mean()

    adv = df["Volume"].rolling(adv_window).mean().iloc[-1]
    last_close = df["Close"].iloc[-1]
    atr = df["atr"].iloc[-1]
    atr_pct = float(atr / last_close) if (pd.notna(atr) and last_close > 0) else np.nan

    # Range efficiency proxy (simple): average daily range divided by ADV (scaled)
    daily_range = (df["High"] - df["Low"]).rolling(adv_window).mean().iloc[-1]
    range_eff = float(daily_range / adv) if (pd.notna(daily_range) and adv and adv > 0) else np.nan

    # Capability over last capability_window rows
    w = int(capability_window)
    tail = df.tail(w)
    hi = float(tail["High"].max())
    lo = float(tail["Low"].min())
    capability = float((hi - lo) / last_close) if last_close > 0 else np.nan

    # Volume persistence over last vol_persist_window rows
    vw = int(vol_persist_window)
    v_tail = df.tail(vw)
    thresh = float(adv * vol_persist_mult)
    vol_persist_60d = float((v_tail["Volume"] >= thresh).mean()) if (pd.notna(adv) and adv > 0 and len(v_tail) > 0) else np.nan

    return {
        "adv": float(adv) if pd.notna(adv) else np.nan,
        "atr_pct": float(atr_pct) if pd.notna(atr_pct) else np.nan,
        "range_eff": float(range_eff) if pd.notna(range_eff) else np.nan,
        "last_close": float(last_close),
        "last_date": df["Date"].iloc[-1].date().isoformat(),
        "capability": capability,
        "vol_persist_60d": vol_persist_60d,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--in-csv", required=True, type=str)
    ap.add_argument("--out-dir", required=True, type=str)

    ap.add_argument("--lookback-days", type=int, default=120)
    ap.add_argument("--adv-window", type=int, default=20)
    ap.add_argument("--atr-window", type=int, default=14)

    ap.add_argument("--min-adv", type=float, default=2_000_000)     # liquidity floor
    ap.add_argument("--min-atr-pct", type=float, default=0.01)      # 1% ATR floor
    ap.add_argument("--max-atr-pct", type=float, default=0.08)      # 8% ATR cap
    ap.add_argument("--max-range-eff", type=float, default=5e-7)    # tune after 1 run

    ap.add_argument("--pause-sec", type=float, default=0.25)        # be polite to host
    ap.add_argument(
        "--source",
        type=str,
        default="stooq",
        choices=["stooq", "yahoo"],
        help="OHLCV source: 'stooq' (default) or 'yahoo' (yfinance).",
    )
    ap.add_argument("--verbose", action="store_true")

    ap.add_argument("--latent-adv-mult", type=float, default=0.5, help="Allow ADV >= min_adv * latent_adv_mult if vol persistence also passes.")
    ap.add_argument("--vol-persist-window", type=int, default=60, help="Window (days) for volume persistence check.")
    ap.add_argument("--vol-persist-mult", type=float, default=0.6, help="Volume persistence threshold as a multiple of ADV.")
    ap.add_argument("--min-vol-persist", type=float, default=0.40, help="Minimum fraction of days in vol_persist_window where Volume >= ADV * vol_persist_mult.")
    ap.add_argument("--capability-window", type=int, default=60, help="Window (days) to estimate move capability via (high-low)/close.")
    ap.add_argument("--min-capability", type=float, default=0.25, help="Minimum capability over capability-window to avoid dead movers.")

    args = ap.parse_args()

    p = Params(
        in_csv=Path(args.in_csv).expanduser().resolve(),
        out_dir=Path(args.out_dir).expanduser().resolve(),
        lookback_days=args.lookback_days,
        adv_window=args.adv_window,
        atr_window=args.atr_window,
        min_adv=args.min_adv,
        min_atr_pct=args.min_atr_pct,
        max_atr_pct=args.max_atr_pct,
        max_range_eff=args.max_range_eff,
        pause_sec=args.pause_sec,
        latent_adv_mult=args.latent_adv_mult,
        vol_persist_window=args.vol_persist_window,
        vol_persist_mult=args.vol_persist_mult,
        min_vol_persist=args.min_vol_persist,
        capability_window=args.capability_window,
        min_capability=args.min_capability,
    )

    p.out_dir.mkdir(parents=True, exist_ok=True)
    ohlcv_dir = p.out_dir.parent / "ohlcv_raw"
    ohlcv_dir.mkdir(parents=True, exist_ok=True)

    candidates = pd.read_csv(p.in_csv)
    if "issueSymbolIdentifier" not in candidates.columns:
        raise ValueError("Input CSV missing issueSymbolIdentifier")

    tickers = sorted(set(candidates["issueSymbolIdentifier"].astype(str).str.upper().str.strip()))
    rows = []

    with requests.Session() as sess:
        for i, t in enumerate(tickers, 1):
            sym = stooq_symbol(t)
            try:
                if args.source == "yahoo":
                    df = fetch_yahoo_daily(sym)
                else:
                    try:
                        df = fetch_stooq_daily_csv(sym, sess)
                    except ValueError as ve:
                        msg = str(ve)
                        # Stooq daily cap / rate limit -> fall back to Yahoo
                        if "Exceeded the daily hits limit" in msg or "Exceeded" in msg:
                            df = fetch_yahoo_daily(sym)
                        else:
                            raise

                # Keep last N days only (speed + enough for ADV/ATR)
                df = df[df["Date"] >= (df["Date"].max() - pd.Timedelta(days=p.lookback_days))].copy()
                if len(df) < max(p.adv_window, p.atr_window) + 5:
                    continue

                metrics = compute_metrics(df, p.adv_window, p.atr_window, p.capability_window, p.vol_persist_window, p.vol_persist_mult)
                metrics["ticker"] = t
                metrics["stooq_symbol"] = sym

                # cache raw ohlcv for later steps
                df.to_csv(ohlcv_dir / f"{t}.csv", index=False)

                rows.append(metrics)

            except Exception as e:
                # skip tickers Stooq cannot resolve, but log a few failures
                if args.verbose and i <= 30:
                    print(f"FAIL {t} -> {sym}: {type(e).__name__}: {e}")
                continue

            if p.pause_sec > 0:
                time.sleep(p.pause_sec)

    out = pd.DataFrame(rows)

    # Ensure new columns exist in outputs even if empty
    for col in ["capability", "vol_persist_60d"]:
        if col not in out.columns:
            out[col] = np.nan

    # Output paths
    out_path_all = p.out_dir / f"step2_metrics_{p.in_csv.stem}.csv"
    out_path_pass = p.out_dir / f"step2_tradable_{p.in_csv.stem}.csv"

    # If nothing downloaded, write empty outputs and exit cleanly
    if out.empty:
        out.to_csv(out_path_all, index=False)
        out.to_csv(out_path_pass, index=False)
        print(f"Universe: {len(tickers)} tickers")
        print(f"No OHLCV data returned for this run (source={args.source}).")
        print("Likely causes: rate limit, network issue, or symbol mapping mismatch.")
        print(f"Metrics written: {out_path_all}")
        print(f"Tradable written: {out_path_pass}")
        return 0

    # Apply Step 2 filters with tiered liquidity and capability floor
    out["pass_adv_main"] = out["adv"] >= p.min_adv
    out["pass_adv_latent"] = (out["adv"] >= (p.min_adv * p.latent_adv_mult)) & (out["vol_persist_60d"] >= p.min_vol_persist)
    out["pass_adv"] = out["pass_adv_main"] | out["pass_adv_latent"]

    out["pass_atr"] = out["atr_pct"].between(p.min_atr_pct, p.max_atr_pct, inclusive="both")
    out["pass_eff"] = out["range_eff"] <= p.max_range_eff
    out["pass_capability"] = out["capability"] >= p.min_capability

    out["step2_pass"] = out["pass_adv"] & out["pass_atr"] & out["pass_eff"] & out["pass_capability"]
    tradable = out[out["step2_pass"]].copy()

    out.to_csv(out_path_all, index=False)
    tradable.to_csv(out_path_pass, index=False)

    print(f"Universe: {len(tickers)} tickers")
    print(f"Metrics written: {out_path_all}")
    print(f"Tradable written: {out_path_pass}")
    print(f"Pass ADV (main): {int(out['pass_adv_main'].sum())}")
    print(f"Pass ADV (latent): {int(out['pass_adv_latent'].sum())}")
    print(f"Pass ATR: {int(out['pass_atr'].sum())}")
    print(f"Pass Efficiency: {int(out['pass_eff'].sum())}")
    print(f"Pass Capability: {int(out['pass_capability'].sum())}")
    print(f"Tradable count: {len(tradable)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())