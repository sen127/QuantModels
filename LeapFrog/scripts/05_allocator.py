"""Step 05: Rank and allocate signals into a trade sheet.
Inputs:
- LeapFrog/data/outputs/step04_latest.parquet
Outputs:
- LeapFrog/data/outputs/step05_latest.parquet
"""

from __future__ import annotations

import math
import pandas as pd

from LeapFrog.lib import io_utils, logging_utils

def _conf_weight(conf: str) -> float:
    return {"HIGH": 1.0, "MED": 0.7, "LOW": 0.3}.get(conf, 0.3)

OUTPUT_COLUMNS = [
    "ticker",
    "event_id",
    "side",
    "entry_model",
    "entry_level",
    "stop_level",
    "target1",
    "target2",
    "time_stop_bdays",
    "size_mult",
    "strength_score",
    "confidence",
    "rank_score",
    "shares",
]

def main() -> None:
    log = logging_utils.get_logger("LeapFrog/data/logs/05_allocator.log")

    signals_df = io_utils.read_parquet("LeapFrog/data/outputs/step04_latest.parquet")
    if signals_df is None or signals_df.empty:
        log(message="No signals in step04_latest.")
        empty_df = pd.DataFrame(columns=OUTPUT_COLUMNS)
        io_utils.write_step_artifacts(empty_df, "step05")
        return
    if "signal_state" in signals_df.columns:
        signals_df = signals_df[signals_df["signal_state"].astype(str).str.upper().eq("ACTIVE")].copy()
        if signals_df.empty:
            log(message="No ACTIVE signals after filtering step04_latest.")
            empty_df = pd.DataFrame(columns=OUTPUT_COLUMNS)
            io_utils.write_step_artifacts(empty_df, "step05")
            return

    equity = 50_000
    base_risk = equity * 0.0075

    signals_df["rank_score"] = signals_df.apply(
        lambda r: 0.6 * float(r.get("strength_score", 0)) + 0.4 * _conf_weight(r.get("confidence", "LOW")),
        axis=1,
    )

    signals_df = signals_df.sort_values("rank_score", ascending=False).head(6)

    sheet = []
    for _, r in signals_df.iterrows():
        try:
            entry = float(r["entry_level"])
            stop = float(r["stop_level"])
            risk_per_share = abs(entry - stop)
            if risk_per_share <= 0 or math.isnan(risk_per_share):
                continue
            shares = math.floor(base_risk / risk_per_share)
            sheet.append({**r.to_dict(), "shares": shares})
        except:
            continue

    sheet_df = pd.DataFrame(sheet)
    io_utils.write_step_artifacts(sheet_df, "step05")
    log(message=f"Allocated {len(sheet_df)} trades.")
    print(
        f"[step05] allocations={len(sheet_df)} | "
        "outputs=LeapFrog/data/outputs/step05_latest.parquet"
    )

if __name__ == "__main__":
    main()
