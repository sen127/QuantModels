import pandas as pd
from pathlib import Path
from datetime import datetime, timezone, timedelta
import os


_FAILURE_REGISTRY_COLUMNS = [
    "ticker",
    "error_type",
    "message",
    "first_failure_at",
    "last_failure_at",
    "failure_count",
    "next_retry_at",
    "is_permanent",
]

class FailureRegistry:
    """
    Centralized registry to track and manage ticker failures across different domains.
    Prevents unnecessary API hammering for known-bad tickers.
    """
    def __init__(self, domain: str, registry_root: str = "market_data/processed/failures"):
        self.domain = domain
        self.registry_dir = Path(registry_root)
        self.registry_path = self.registry_dir / f"{domain}_failures.parquet"
        self.registry_dir.mkdir(parents=True, exist_ok=True)
        self.df = self._load()

    def _load(self):
        if self.registry_path.exists():
            try:
                df = pd.read_parquet(self.registry_path)
                if df is None or df.empty:
                    return pd.DataFrame(columns=_FAILURE_REGISTRY_COLUMNS)
                for col in _FAILURE_REGISTRY_COLUMNS:
                    if col not in df.columns:
                        df[col] = pd.NA
                return df[_FAILURE_REGISTRY_COLUMNS].copy()
            except Exception:
                ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
                quarantine = self.registry_path.with_suffix(f".corrupt_{ts}.parquet")
                try:
                    self.registry_path.rename(quarantine)
                except Exception:
                    pass
        return pd.DataFrame(columns=_FAILURE_REGISTRY_COLUMNS)

    def save(self):
        self.df.to_parquet(self.registry_path)

    def should_skip(self, ticker: str, force_retry: bool = False) -> bool:
        if force_retry:
            return False
        
        row = self.df[self.df["ticker"] == ticker]
        if row.empty:
            return False
        
        is_permanent = row.iloc[0]["is_permanent"]
        next_retry = row.iloc[0]["next_retry_at"]
        
        now = datetime.now(timezone.utc).replace(tzinfo=None) # Keep naive for parquet compatibility if needed
        if next_retry and now < next_retry:
            return True
            
        return False

    def record_failure(self, ticker: str, error_type: str, message: str, is_permanent: bool = False):
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        
        if ticker in self.df["ticker"].values:
            idx = self.df[self.df["ticker"] == ticker].index[0]
            count = self.df.at[idx, "failure_count"] + 1
            self.df.at[idx, "last_failure_at"] = now
            self.df.at[idx, "failure_count"] = count
            self.df.at[idx, "error_type"] = error_type
            self.df.at[idx, "message"] = message
            
            # Policy: Exponential backoff or Cooldown
            if is_permanent or count >= 5:
                self.df.at[idx, "is_permanent"] = True
                self.df.at[idx, "next_retry_at"] = now + timedelta(days=30)
            elif count >= 2:
                self.df.at[idx, "next_retry_at"] = now + timedelta(days=7)
            else:
                self.df.at[idx, "next_retry_at"] = now + timedelta(hours=24)
        else:
            new_row = {
                "ticker": ticker,
                "error_type": error_type,
                "message": str(message),
                "first_failure_at": now,
                "last_failure_at": now,
                "failure_count": 1,
                "next_retry_at": now + timedelta(hours=24),
                "is_permanent": is_permanent
            }
            self.df = pd.concat([self.df, pd.DataFrame([new_row])], ignore_index=True)
        self.save()

    def mark_success(self, ticker: str):
        if ticker in self.df["ticker"].values:
            self.df = self.df[self.df["ticker"] != ticker].reset_index(drop=True)
            self.save()
