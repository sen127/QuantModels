#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pandas as pd

import hd_v6_signal_filter as v6


def _resolve_path(path_like: str, repo_root: Path) -> Path:
    p = Path(str(path_like)).expanduser()
    if not p.is_absolute():
        p = (repo_root / p).resolve()
    return p


def _mode_folder_name(mode: str) -> str:
    return str(mode).strip().lower()


def _pack_metric_row(mode: str, bucket: str, payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "mode": mode,
        "bucket": bucket,
        "rows": int(payload.get("rows", 0) or 0),
        "n_4d": int(payload.get("n_4d", 0) or 0),
        "win_4d_pct": payload.get("win_4d_pct"),
        "avg_4d_pct": payload.get("avg_4d_pct"),
        "n_5d": int(payload.get("n_5d", 0) or 0),
        "win_5d_pct": payload.get("win_5d_pct"),
        "avg_5d_pct": payload.get("avg_5d_pct"),
        "n_10d": int(payload.get("n_10d", 0) or 0),
        "win_10d_pct": payload.get("win_10d_pct"),
        "avg_10d_pct": payload.get("avg_10d_pct"),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Run V6 RSI/SMA filters across direction streams and write per-mode annotated CSVs.")
    ap.add_argument("--input", required=True, type=str, help="Input hd_parameter_analysis CSV/Parquet.")
    ap.add_argument(
        "--out-root",
        type=str,
        default="",
        help="Output root directory for stream folders. Default: <input_parent>/v6_streams_rsi<LONG>_short<SHORT>",
    )
    ap.add_argument("--long-rsi-min", type=float, default=55.0, help="LONG rule: RSI must be > this value.")
    ap.add_argument("--short-rsi-max", type=float, default=30.0, help="SHORT rule: RSI must be < this value.")
    args = ap.parse_args()

    repo_root = Path(__file__).resolve().parents[3]
    inp = _resolve_path(args.input, repo_root)
    if not inp.exists():
        raise FileNotFoundError(f"Input not found: {inp}")

    if inp.suffix.lower() == ".parquet":
        df = pd.read_parquet(inp).copy()
    else:
        df = pd.read_csv(inp, low_memory=False).copy()

    long_rsi = float(args.long_rsi_min)
    short_rsi = float(args.short_rsi_max)

    default_out = inp.parent / f"v6_streams_rsi{int(long_rsi)}_short{int(short_rsi)}"
    out_root = _resolve_path(args.out_root, repo_root) if str(args.out_root).strip() else default_out
    out_root.mkdir(parents=True, exist_ok=True)

    modes = ["legacy_only", "final_only", "mix_legacy_short_wins"]
    comp_rows: list[dict[str, Any]] = []

    for mode in modes:
        mode_dir = out_root / _mode_folder_name(mode)
        mode_dir.mkdir(parents=True, exist_ok=True)

        annotated, _, _, summary = v6._build_v6(
            df,
            long_rsi_min=long_rsi,
            short_rsi_max=short_rsi,
            direction_mode=mode,
        )

        annotated_path = mode_dir / f"{inp.stem}_v6_{mode}_annotated.csv"
        summary_path = mode_dir / f"{inp.stem}_v6_{mode}_summary.json"

        annotated.to_csv(annotated_path, index=False)
        summary_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")

        comp_rows.append(_pack_metric_row(mode, "all", summary.get("performance_all_allowed", {})))
        comp_rows.append(_pack_metric_row(mode, "long", summary.get("performance_long_allowed", {})))
        comp_rows.append(_pack_metric_row(mode, "short", summary.get("performance_short_allowed", {})))

        print(
            f"[{mode}] candidates={summary['candidate_rows']} allowed={summary['allowed_rows']} "
            f"(LONG={summary['allowed_long']}, SHORT={summary['allowed_short']})"
        )
        print(f"[{mode}] wrote annotated={annotated_path}")
        print(f"[{mode}] wrote summary={summary_path}")

        del annotated

    comp = pd.DataFrame(comp_rows)
    comp_path = out_root / f"{inp.stem}_v6_streams_comparison.csv"
    comp.to_csv(comp_path, index=False)
    print(f"[comparison] wrote {comp_path}")


if __name__ == "__main__":
    main()
