"""I/O utilities.
- Read/write parquet/CSV
- Canonical artifact writers for live and backtest flows
"""

from __future__ import annotations

import os
import json
import hashlib
import re
import shutil
from datetime import datetime, timezone
from typing import Any


try:
    import pandas as pd
except Exception:  # pragma: no cover
    pd = None

try:
    import numpy as np
except Exception:  # pragma: no cover
    np = None


def read_parquet(path: str):
    if pd is None:
        raise ImportError("pandas is required to read parquet")
    if not os.path.exists(path):
        return None
    return pd.read_parquet(path)


def write_parquet(df, path: str) -> None:
    if pd is None:
        raise ImportError("pandas is required to write parquet")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    df = _parquet_compatible(df)
    df.to_parquet(path, index=False)


def read_csv(path: str):
    if pd is None:
        raise ImportError("pandas is required to read csv")
    if not os.path.exists(path):
        return None
    try:
        return pd.read_csv(path)
    except Exception as exc:
        # Empty CSV placeholders are expected occasionally during rolling runs.
        if exc.__class__.__name__ == "EmptyDataError":
            return pd.DataFrame()
        raise


def write_csv(df, path: str) -> None:
    if pd is None:
        raise ImportError("pandas is required to write csv")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    df.to_csv(path, index=False)


def _schema_hash(df) -> str:
    if df is None or not hasattr(df, "columns"):
        return ""
    parts = [f"{str(col)}:{str(df[col].dtype)}" for col in df.columns]
    payload = "|".join(parts).encode("utf-8")
    return hashlib.sha1(payload).hexdigest()


def write_step_sidecar(
    step_id: str,
    df,
    *,
    base_dir: str = "LeapFrog/data",
    run_id: str | None = None,
    status: str | None = None,
) -> None:
    row_count = int(len(df)) if df is not None and hasattr(df, "__len__") else 0
    normalized_status = str(status or ("empty" if row_count == 0 else "ok")).strip().lower()
    if normalized_status not in {"ok", "empty", "error"}:
        normalized_status = "ok"

    payload = {
        "run_id": str(run_id or os.environ.get("QM_LEAPFROG_RUN_ID", "")).strip()
        or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
        "step_name": str(step_id),
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "status": normalized_status,
        "row_count": row_count,
        "schema_hash": _schema_hash(df),
    }
    out_path = os.path.join(base_dir, "logs", "json", f"{step_id}_latest.meta.json")
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)


def _env_enabled(name: str, default: str = "0") -> bool:
    return str(os.environ.get(name, default)).strip() in {"1", "true", "TRUE", "yes", "YES"}


def _append_parquet(path: str, df) -> None:
    if pd is None:
        raise ImportError("pandas is required to write parquet")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.exists(path):
        try:
            old = read_parquet(path)
            # If there's new data and old data, combine them. Otherwise, use whichever exists.
            if df is not None and not df.empty and old is not None and not old.empty:
                old_clean = old.dropna(axis=1, how="all")
                new_clean = df.dropna(axis=1, how="all")
                df = pd.concat([old_clean, new_clean], ignore_index=True, sort=False)
            elif old is not None and not old.empty:
                df = old
            # If 'old' is empty/None and 'df' has data, we just use 'df' as is.
        except Exception:
            # On read failure of the old file, just overwrite with the new df.
            pass
    df = _parquet_compatible(df)
    write_parquet(df, path)


def _prune_outputs_csv_24h(base_dir: str = "LeapFrog/data", retention_hours: int = 24) -> None:
    """
    Keep *_latest.* intact, and archive dated output CSVs older than retention window.
    Dated files are matched by: step*_YYYYMMDD.csv.
    Expired files are moved to .trash (same workspace), not deleted.
    """
    outputs_dir = os.path.join(base_dir, "outputs")
    if not os.path.isdir(outputs_dir):
        return

    cutoff_ts = datetime.now(timezone.utc).timestamp() - float(retention_hours * 3600)
    root_dir = os.path.abspath(os.path.join(base_dir, "..", ".."))
    trash_dir = os.path.join(root_dir, ".trash", "LeapFrog", "outputs")
    os.makedirs(trash_dir, exist_ok=True)

    pat = re.compile(r"^step[0-9A-Za-z_]+_\d{8}\.csv$")
    for name in os.listdir(outputs_dir):
        if not pat.match(name):
            continue
        src = os.path.join(outputs_dir, name)
        try:
            if not os.path.isfile(src):
                continue
            if os.path.getmtime(src) > cutoff_ts:
                continue

            dst = os.path.join(trash_dir, name)
            if os.path.exists(dst):
                base, ext = os.path.splitext(name)
                stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                dst = os.path.join(trash_dir, f"{base}_{stamp}{ext}")
            shutil.move(src, dst)
            print(f"[io_utils] pruned_to_trash: {src} -> {dst}")
        except Exception as exc:
            print(f"[io_utils] prune_skip: {src} ({exc})")


def _parquet_compatible(df):
    if pd is None:
        raise ImportError("pandas is required to write parquet")
    nested_types = (list, dict, tuple, set)
    if np is not None:
        nested_types = nested_types + (np.ndarray,)

    out = df.copy()
    for col in out.columns:
        s = out[col]
        if not s.map(lambda v: isinstance(v, nested_types)).any():
            continue
        out[col] = s.map(
            lambda v: json.dumps(v.tolist(), ensure_ascii=True, default=str)
            if (np is not None and isinstance(v, np.ndarray))
            else json.dumps(v, ensure_ascii=True, default=str)
            if isinstance(v, nested_types)
            else v
        )
    return out


def to_rows(df_or_rows: Any) -> list[dict]:
    if df_or_rows is None:
        return []
    if isinstance(df_or_rows, list):
        return [dict(r) for r in df_or_rows]
    if isinstance(df_or_rows, dict):
        return [dict(df_or_rows)]
    if hasattr(df_or_rows, "to_dict"):
        return [dict(r) for r in df_or_rows.to_dict(orient="records")]
    raise TypeError("Unsupported data type")


def to_df(rows: list[dict]):
    if pd is None:
        raise ImportError("pandas is required to build dataframes")
    return pd.DataFrame(rows)


def write_step_artifacts(df, step_id: str, base_dir: str = "LeapFrog/data") -> None:
    """
    Writes canonical live artifacts for a given step.
    Follows QuantModels Universal Architecture:
    - outputs/step_latest.csv (Machine/Human readable, overwritten daily)
    - tape/step.parquet (Permanent cumulative history)
    """
    from datetime import datetime, timezone, date
    now = datetime.now(timezone.utc)
    date_str = now.strftime("%Y-%m-%d")
    incoming_empty = hasattr(df, "empty") and bool(df.empty)

    # 1. Output (CSV)
    # a) Latest snapshot (overwrite each run)
    latest_path = os.path.join(base_dir, "outputs", f"{step_id}_latest.csv")
    write_csv(df, latest_path)

    # b) Daily rollup (append within same day, de-dup)
    daily_path = os.path.join(base_dir, "outputs", f"{step_id}_{now.strftime('%Y%m%d')}.csv")
    if os.path.exists(daily_path) and not incoming_empty:
        try:
            existing_df = read_csv(daily_path)
            if existing_df is not None and not existing_df.empty:
                if df is not None and not df.empty:
                    df_daily = pd.concat([existing_df, df], ignore_index=True)
                else:
                    df_daily = existing_df

                if "event_id" in df_daily.columns:
                    df_daily = df_daily.drop_duplicates(subset=["event_id"], keep="last")
                elif "ticker" in df_daily.columns and "side" in df_daily.columns:
                    if "signal_state" in df_daily.columns:
                        df_daily = df_daily.drop_duplicates(subset=["ticker", "side", "signal_state"], keep="last")
                    else:
                        df_daily = df_daily.drop_duplicates(subset=["ticker", "side"], keep="last")
                write_csv(df_daily, daily_path)
            else:
                write_csv(df, daily_path)
        except Exception as e:
            print(f"Warning: Could not append to daily {step_id}: {e}")
            write_csv(df, daily_path)
    else:
        write_csv(df, daily_path)

    # 1b. FLAT LATEST (Parquet for machine-readable diagnostics)
    flat_latest = os.path.join(base_dir, "outputs", f"{step_id}_latest.parquet")
    write_parquet(df, flat_latest)
    write_step_sidecar(step_id, df, base_dir=base_dir)
    _prune_outputs_csv_24h(base_dir=base_dir, retention_hours=24)

    if incoming_empty:
        return

    # 2. TAPE (Permanent append-only parquet)
    tape_path = os.path.join(base_dir, "tape", f"{step_id}.parquet")
    tape_df = df.copy()
    tape_df["_record_step"] = step_id
    tape_df["_record_asof_date"] = date_str
    tape_df["_record_asof_hhmm"] = now.strftime("%H%M")
    _append_parquet(tape_path, tape_df)


def write_backtest_artifacts(df, step_id: str, run_id: str, base_dir: str = "LeapFrog/data/backtests") -> None:
    """
    Legacy backtest writer - preserved for compatibility but discouraged.
    """
    tape_path = os.path.join(base_dir, "tape", f"{step_id}.parquet")
    _append_parquet(tape_path, df)
