#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pandas as pd

ROOT_DIR = Path(__file__).resolve().parents[3]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


def _latest_file(root: Path, pattern: str) -> Path | None:
    files = [p for p in root.glob(pattern) if p.is_file()]
    if not files:
        return None
    return max(files, key=lambda p: p.stat().st_mtime)


def _read_table(path: Path | None) -> pd.DataFrame:
    if path is None or not path.exists():
        return pd.DataFrame()
    return pd.read_csv(path)


def _norm_text(series: pd.Series) -> pd.Series:
    return series.fillna("").astype(str).str.upper().str.strip()


def _step5_key(df: pd.DataFrame) -> pd.Series:
    out = df.copy()
    if "signal_key" in out.columns:
        sig = out["signal_key"].fillna("").astype(str).str.strip()
        if (sig != "").any():
            return _norm_text(sig)
    out["ticker"] = _norm_text(out.get("ticker", pd.Series(index=out.index)))
    signal_date = out.get("signal_date")
    if signal_date is None:
        signal_date = out.get("last_date", pd.Series(index=out.index))
    out["signal_date"] = pd.to_datetime(signal_date, errors="coerce").dt.strftime("%Y-%m-%d").fillna("")
    side = out.get("side")
    if side is None:
        side = out.get("entry_direction", pd.Series(index=out.index))
    out["side"] = _norm_text(side)
    return out["ticker"] + "|" + out["signal_date"] + "|" + out["side"]


def _simple_key(df: pd.DataFrame, cols: list[str]) -> pd.Series:
    out = df.copy()
    keys = []
    for col in cols:
        keys.append(_norm_text(out.get(col, pd.Series(index=out.index))))
    key = keys[0]
    for nxt in keys[1:]:
        key = key + "|" + nxt
    return key


def _compare_keyed_frames(
    left: pd.DataFrame,
    right: pd.DataFrame,
    key_func,
    compare_cols: list[str],
) -> dict[str, object]:
    l = left.copy()
    r = right.copy()
    l["_key"] = key_func(l)
    r["_key"] = key_func(r)
    l = l.sort_values("_key", kind="mergesort").drop_duplicates("_key", keep="last")
    r = r.sort_values("_key", kind="mergesort").drop_duplicates("_key", keep="last")
    left_keys = set(l["_key"].tolist())
    right_keys = set(r["_key"].tolist())
    diff = {
        "left_rows": int(len(left)),
        "right_rows": int(len(right)),
        "left_unique_keys": int(len(left_keys)),
        "right_unique_keys": int(len(right_keys)),
        "left_only_keys": sorted(left_keys - right_keys)[:20],
        "right_only_keys": sorted(right_keys - left_keys)[:20],
        "column_mismatches": {},
    }
    common = sorted(left_keys & right_keys)
    if common:
        li = l.set_index("_key", drop=False)
        ri = r.set_index("_key", drop=False)
        for col in compare_cols:
            if col not in li.columns or col not in ri.columns:
                continue
            mismatches = []
            for key in common:
                lv = li.at[key, col]
                rv = ri.at[key, col]
                if pd.isna(lv) and pd.isna(rv):
                    continue
                if str(lv) != str(rv):
                    mismatches.append(key)
            if mismatches:
                diff["column_mismatches"][col] = mismatches[:20]
    diff["match"] = not diff["left_only_keys"] and not diff["right_only_keys"] and not diff["column_mismatches"]
    return diff


def _compare_step5(root_a: Path, root_b: Path, tier: str) -> dict[str, object]:
    left = _read_table(_latest_file(root_a, f"step5_entry_*_{tier}_v6e.csv") or _latest_file(root_a, f"step5_entry_*_{tier}.csv"))
    right = _read_table(_latest_file(root_b, f"step5_entry_*_{tier}_v6e.csv") or _latest_file(root_b, f"step5_entry_*_{tier}.csv"))
    return _compare_keyed_frames(left, right, _step5_key, ["v6_system_id", "v6_priority", "v6_gate_reason", "blocked_reason_code"])


def _compare_step7_orders(root_a: Path, root_b: Path, tier: str) -> dict[str, object]:
    left = _read_table(_latest_file(root_a, f"step7_orders_*_{tier}.csv"))
    right = _read_table(_latest_file(root_b, f"step7_orders_*_{tier}.csv"))
    def _order_key(df: pd.DataFrame) -> pd.Series:
        if "signal_key" in df.columns:
            sig = df["signal_key"].fillna("").astype(str).str.strip()
            if (sig != "").any():
                return _norm_text(sig)
        return _simple_key(df, ["ticker", "side"])
    return _compare_keyed_frames(left, right, _order_key, ["qty", "shares", "order_type", "entry_price", "stop_price"])


def _compare_step7_blocked(root_a: Path, root_b: Path, tier: str) -> dict[str, object]:
    left = _read_table(_latest_file(root_a, f"step7_blocked_*_{tier}.csv"))
    right = _read_table(_latest_file(root_b, f"step7_blocked_*_{tier}.csv"))
    def _blocked_key(df: pd.DataFrame) -> pd.Series:
        if "signal_key" in df.columns:
            sig = df["signal_key"].fillna("").astype(str).str.strip()
            if (sig != "").any():
                return _norm_text(sig)
        return _simple_key(df, ["ticker", "side"])
    return _compare_keyed_frames(left, right, _blocked_key, ["blocked_reason_code", "reason", "readiness_fail_reason"])


def main() -> int:
    ap = argparse.ArgumentParser(description="Compare HoneyDew core outputs for equivalence.")
    ap.add_argument("--baseline-dir", required=True)
    ap.add_argument("--candidate-dir", required=True)
    args = ap.parse_args()

    baseline = Path(args.baseline_dir).expanduser().resolve()
    candidate = Path(args.candidate_dir).expanduser().resolve()
    summary = {}
    overall_match = True
    for tier in ("T1", "T2"):
        summary[f"step5_{tier}"] = _compare_step5(baseline, candidate, tier)
        summary[f"step7_orders_{tier}"] = _compare_step7_orders(baseline, candidate, tier)
        summary[f"step7_blocked_{tier}"] = _compare_step7_blocked(baseline, candidate, tier)
    for item in summary.values():
        if not bool(item.get("match", False)):
            overall_match = False
            break
    print(json.dumps({"match": overall_match, "summary": summary}, indent=2))
    return 0 if overall_match else 1


if __name__ == "__main__":
    raise SystemExit(main())
