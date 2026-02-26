#!/usr/bin/env python3
"""Shared HoneyDew pipeline contracts and atomic file writers."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Mapping, Sequence

import pandas as pd


STEP97_SNAPSHOT_REQUIRED = ("ticker", "cp", "strike", "expiry")
STEP98_FEATURES_REQUIRED = ("ticker", "gamma_regime", "gamma_core_valid")
STEP99_SNAPSHOT_REQUIRED = (
    "ticker",
    "decision",
    "gate_pass",
    "gate_score",
    "entry_price",
    "target_zone",
    "stop_zone",
)
STEP114_INPUT_REQUIRED = STEP99_SNAPSHOT_REQUIRED
STEP114_CANDIDATES_REQUIRED = ("ticker", "side", "signal_state")
STEP114_ACTIONS_REQUIRED = ("action", "ticker", "side")
STEP114_ACTIVE_REQUIRED = ("position_id", "ticker", "side")


def missing_columns(df: pd.DataFrame, required: Sequence[str]) -> list[str]:
    return [c for c in required if c not in df.columns]


def ensure_columns(df: pd.DataFrame, columns: Sequence[str]) -> pd.DataFrame:
    out = df.copy()
    for c in columns:
        if c not in out.columns:
            out[c] = pd.Series([pd.NA] * len(out), index=out.index, dtype=object)
    return out


def require_columns(df: pd.DataFrame, required: Sequence[str], label: str) -> None:
    missing = missing_columns(df, required)
    if missing:
        raise ValueError(f"[{label}] missing required columns: {missing}")


def validate_table(
    df: pd.DataFrame,
    required: Sequence[str],
    label: str,
    min_rows: int = 0,
) -> None:
    require_columns(df, required, label)
    if len(df) < int(min_rows):
        raise ValueError(f"[{label}] rows={len(df)} < min_rows={int(min_rows)}")


def parquet_columns(path: Path) -> list[str]:
    try:
        import pyarrow.parquet as pq

        return list(pq.ParquetFile(path).schema.names)
    except Exception:
        return []


def _tmp_path(path: Path) -> Path:
    token = uuid.uuid4().hex
    suffix = f".tmp{path.suffix}" if path.suffix else ".tmp"
    return path.with_name(f".{path.name}.{token}{suffix}")


def atomic_write_csv(df: pd.DataFrame, path: Path, index: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = _tmp_path(path)
    try:
        df.to_csv(tmp, index=index)
        tmp.replace(path)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def atomic_write_parquet(df: pd.DataFrame, path: Path, index: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = _tmp_path(path)
    try:
        df.to_parquet(tmp, index=index)
        tmp.replace(path)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def atomic_write_parquet_with_csv_fallback(
    df: pd.DataFrame,
    parquet_path: Path,
    index: bool = False,
) -> Path:
    try:
        atomic_write_parquet(df, parquet_path, index=index)
        return parquet_path
    except Exception:
        csv_path = parquet_path.with_suffix(".csv")
        atomic_write_csv(df, csv_path, index=index)
        return csv_path


def atomic_write_text(text: str, path: Path, encoding: str = "utf-8") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = _tmp_path(path)
    try:
        tmp.write_text(text, encoding=encoding)
        tmp.replace(path)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def atomic_write_json(
    payload: Mapping[str, object],
    path: Path,
    indent: int = 2,
) -> None:
    text = json.dumps(payload, indent=indent)
    atomic_write_text(text, path)
