#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np
import pandas as pd


ROOT_DIR = Path(__file__).resolve().parents[3]
SCRIPT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

try:
    from step5_v6e_system10_gate import (  # type: ignore
        SHORT_SYSTEM_RULES,
        SYSTEM2_CONVERTED_ID,
        SYSTEM2_CONVERTED_PRIORITY,
        SYSTEM_RULES,
    )
except Exception as e:  # pragma: no cover
    raise RuntimeError(f"Unable to import static v6 system priorities from step5_v6e_system10_gate.py: {e}") from e


@dataclass(frozen=True)
class StaticSystem:
    system_id: str
    static_priority: int
    static_rank: int


def _safe_read_csv(path: Path) -> pd.DataFrame:
    if not path.exists() or path.stat().st_size <= 0:
        return pd.DataFrame()
    try:
        return pd.read_csv(path)
    except Exception:
        return pd.DataFrame()


def _iso_week_tag(d: pd.Timestamp) -> str:
    iso = d.isocalendar()
    return f"{int(iso.year)}-W{int(iso.week):02d}"


def _zscore(s: pd.Series) -> pd.Series:
    x = pd.to_numeric(s, errors="coerce")
    mu = float(x.mean(skipna=True))
    sd = float(x.std(skipna=True, ddof=0))
    if not np.isfinite(sd) or sd <= 1e-12:
        return pd.Series(np.zeros(len(x), dtype=float), index=x.index)
    return (x - mu) / sd


def _load_static_systems() -> List[StaticSystem]:
    static_map: Dict[str, int] = {}
    for r in SYSTEM_RULES:
        static_map[str(r.system_id).strip().upper()] = int(r.priority)
    for r in SHORT_SYSTEM_RULES:
        static_map[str(r.system_id).strip().upper()] = int(r.priority)
    static_map[str(SYSTEM2_CONVERTED_ID).strip().upper()] = int(SYSTEM2_CONVERTED_PRIORITY)
    ordered = sorted(static_map.items(), key=lambda kv: (int(kv[1]), str(kv[0])))
    out: List[StaticSystem] = []
    for i, (sid, pr) in enumerate(ordered, start=1):
        out.append(StaticSystem(system_id=sid, static_priority=int(pr), static_rank=i))
    return out


def _pick_col(df: pd.DataFrame, candidates: List[str]) -> Optional[str]:
    for c in candidates:
        if c in df.columns:
            return c
    return None


def _load_recent_exits(exits_csv: Path, asof: pd.Timestamp, lookback_days: int) -> pd.DataFrame:
    df = _safe_read_csv(exits_csv)
    if df.empty:
        return pd.DataFrame(columns=["v6_system_id", "ret", "exit_date"])

    sid_col = _pick_col(df, ["v6_system_id", "system_id"])
    ret_col = _pick_col(df, ["gross_ret", "last_gross", "redd"])
    dt_col = _pick_col(df, ["exit_date", "exit_ts", "event_ts", "last_update_ts", "entry_date"])
    if sid_col is None or ret_col is None or dt_col is None:
        return pd.DataFrame(columns=["v6_system_id", "ret", "exit_date"])

    out = pd.DataFrame(index=df.index)
    out["v6_system_id"] = df[sid_col].astype(str).str.upper().str.strip()
    out["ret"] = pd.to_numeric(df[ret_col], errors="coerce")
    out["exit_date"] = pd.to_datetime(df[dt_col], errors="coerce").dt.normalize()
    out = out.dropna(subset=["ret", "exit_date"])
    out = out[out["v6_system_id"].ne("")].copy()

    start = asof - pd.Timedelta(days=max(1, int(lookback_days)))
    out = out[(out["exit_date"] >= start) & (out["exit_date"] <= asof)].copy()
    if out.empty:
        return out

    age_days = (asof - out["exit_date"]).dt.days.astype(float).clip(lower=0.0)
    out["age_days"] = age_days
    return out


def _filter_known_system_rows(exits: pd.DataFrame, static_systems: List[StaticSystem]) -> pd.DataFrame:
    if exits.empty:
        return exits.copy()
    known = {str(s.system_id).strip().upper() for s in static_systems}
    if not known:
        return pd.DataFrame(columns=list(exits.columns))
    out = exits.copy()
    out["v6_system_id"] = out["v6_system_id"].astype(str).str.upper().str.strip()
    out = out[out["v6_system_id"].isin(known)].copy()
    return out


def _weighted_stats(ret: pd.Series, w: pd.Series) -> Dict[str, float]:
    r = pd.to_numeric(ret, errors="coerce").astype(float).values
    ww = pd.to_numeric(w, errors="coerce").astype(float).values
    m = np.isfinite(r) & np.isfinite(ww) & (ww > 0)
    if not m.any():
        return {"mu": np.nan, "sigma": np.nan, "n_eff": 0.0}
    r = r[m]
    ww = ww[m]
    sw = float(np.sum(ww))
    if sw <= 0:
        return {"mu": np.nan, "sigma": np.nan, "n_eff": 0.0}
    mu = float(np.sum(ww * r) / sw)
    var = float(np.sum(ww * ((r - mu) ** 2)) / sw)
    sigma = math.sqrt(max(var, 0.0))
    n_eff = float((sw**2) / np.sum(ww**2)) if np.sum(ww**2) > 0 else 0.0
    return {"mu": mu, "sigma": sigma, "n_eff": n_eff}


def _health_label(*, n: int, wr: float, avg: float, max_loss: float, min_trades: int) -> str:
    if n < max(1, int(min_trades)):
        return "AMBER"
    if (avg <= -0.01) or (wr < 0.45) or (max_loss <= -0.20):
        return "RED"
    if (avg >= 0.02) and (wr >= 0.55):
        return "GREEN"
    return "AMBER"


def _compute_dynamic(
    static_systems: List[StaticSystem],
    exits: pd.DataFrame,
    half_life_days: float,
    gamma: float,
    k: float,
    max_rank_shift: int,
    min_n_eff: float,
) -> pd.DataFrame:
    rows = [
        {
            "system_id": s.system_id,
            "static_priority": int(s.static_priority),
            "static_rank": int(s.static_rank),
            "n": 0,
            "wr_live": np.nan,
            "avg_live": np.nan,
            "max_win_live": np.nan,
            "max_loss_live": np.nan,
            "health_live": "AMBER",
            "mu_ew": np.nan,
            "sigma_ew": np.nan,
            "n_eff": 0.0,
            "score_dyn_raw": np.nan,
        }
        for s in static_systems
    ]
    tbl = pd.DataFrame(rows)
    if not exits.empty:
        hl = max(1e-6, float(half_life_days))
        exits = exits.copy()
        exits["w"] = np.exp(-math.log(2.0) * (exits["age_days"] / hl))
        grouped = exits.groupby("v6_system_id", dropna=False)
        stat_rows = []
        for sid, g in grouped:
            st = _weighted_stats(g["ret"], g["w"])
            score = np.nan
            ret = pd.to_numeric(g["ret"], errors="coerce")
            ret = ret[np.isfinite(ret)]
            wr_live = float((ret > 0).mean()) if len(ret) > 0 else np.nan
            avg_live = float(ret.mean()) if len(ret) > 0 else np.nan
            max_win_live = float(ret.max()) if len(ret) > 0 else np.nan
            max_loss_live = float(ret.min()) if len(ret) > 0 else np.nan
            if np.isfinite(st["n_eff"]) and st["n_eff"] >= float(min_n_eff):
                denom = float(st["sigma"] + 1e-6) if np.isfinite(st["sigma"]) else np.nan
                if np.isfinite(denom) and denom > 0:
                    shrink = math.sqrt(float(st["n_eff"]) / (float(st["n_eff"]) + max(1e-6, float(k))))
                    score = float((st["mu"] / denom) * shrink)
            stat_rows.append(
                {
                    "system_id": str(sid).strip().upper(),
                    "n": int(len(g)),
                    "wr_live": float(wr_live) if np.isfinite(wr_live) else np.nan,
                    "avg_live": float(avg_live) if np.isfinite(avg_live) else np.nan,
                    "max_win_live": float(max_win_live) if np.isfinite(max_win_live) else np.nan,
                    "max_loss_live": float(max_loss_live) if np.isfinite(max_loss_live) else np.nan,
                    "health_live": _health_label(
                        n=int(len(g)),
                        wr=float(wr_live) if np.isfinite(wr_live) else 0.0,
                        avg=float(avg_live) if np.isfinite(avg_live) else 0.0,
                        max_loss=float(max_loss_live) if np.isfinite(max_loss_live) else 0.0,
                        min_trades=max(1, int(min_n_eff)),
                    ),
                    "mu_ew": float(st["mu"]) if np.isfinite(st["mu"]) else np.nan,
                    "sigma_ew": float(st["sigma"]) if np.isfinite(st["sigma"]) else np.nan,
                    "n_eff": float(st["n_eff"]) if np.isfinite(st["n_eff"]) else 0.0,
                    "score_dyn_raw": float(score) if np.isfinite(score) else np.nan,
                }
            )
        stats = pd.DataFrame(stat_rows)
        if not stats.empty:
            tbl = tbl.merge(stats, on="system_id", how="left", suffixes=("", "_new"))
            for c in [
                "n",
                "wr_live",
                "avg_live",
                "max_win_live",
                "max_loss_live",
                "health_live",
                "mu_ew",
                "sigma_ew",
                "n_eff",
                "score_dyn_raw",
            ]:
                c_new = f"{c}_new"
                if c_new in tbl.columns:
                    tbl[c] = tbl[c_new].combine_first(tbl[c])
                    tbl = tbl.drop(columns=[c_new])

    tbl["n"] = pd.to_numeric(tbl["n"], errors="coerce").fillna(0).astype(int)
    tbl["n_eff"] = pd.to_numeric(tbl["n_eff"], errors="coerce").fillna(0.0)
    tbl["static_score"] = -pd.to_numeric(tbl["static_rank"], errors="coerce").astype(float)
    tbl["z_static"] = _zscore(tbl["static_score"])

    dyn_raw = pd.to_numeric(tbl["score_dyn_raw"], errors="coerce")
    dyn_finite = dyn_raw[np.isfinite(dyn_raw)]
    if len(dyn_finite) >= 2:
        dyn_z = (dyn_raw - float(dyn_finite.mean())) / float(dyn_finite.std(ddof=0))
        dyn_z = dyn_z.where(np.isfinite(dyn_z), 0.0)
    else:
        dyn_z = pd.Series(np.zeros(len(tbl), dtype=float), index=tbl.index)
    tbl["z_dynamic"] = dyn_z.astype(float)

    g = float(np.clip(gamma, 0.0, 1.0))
    tbl["score_final"] = (g * tbl["z_static"]) + ((1.0 - g) * tbl["z_dynamic"])
    tbl = tbl.sort_values(["score_final", "static_rank"], ascending=[False, True], kind="mergesort").reset_index(drop=True)
    tbl["raw_rank"] = np.arange(1, len(tbl) + 1, dtype=int)

    max_shift = max(0, int(max_rank_shift))
    delta = tbl["raw_rank"] - tbl["static_rank"]
    tbl["target_rank"] = tbl["static_rank"] + delta.clip(lower=-max_shift, upper=max_shift)
    tbl = tbl.sort_values(["target_rank", "score_final", "static_rank"], ascending=[True, False, True], kind="mergesort").reset_index(drop=True)
    tbl["new_rank"] = np.arange(1, len(tbl) + 1, dtype=int)

    ladder = sorted([int(s.static_priority) for s in static_systems])
    if len(ladder) != len(tbl):
        ladder = list(range(1, len(tbl) + 1))
    tbl["new_priority"] = tbl["new_rank"].map(lambda r: int(ladder[int(r) - 1]))
    tbl["priority_moved"] = (tbl["new_priority"] != tbl["static_priority"]).astype(int)
    return tbl


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Update weekly dynamic priority overrides for V6 systems.")
    p.add_argument("--exits-csv", default="HoneyDew/data/live/step7_core/ledger/exits.csv", type=str)
    p.add_argument("--out-json", default="HoneyDew/config/v6_dynamic_priority.json", type=str)
    p.add_argument("--asof-date", default="", type=str, help="YYYY-MM-DD (default: today)")
    p.add_argument("--lookback-days", default=35, type=int)
    p.add_argument("--half-life-days", default=20.0, type=float)
    p.add_argument("--gamma", default=0.75, type=float, help="Shrink weight toward static priority.")
    p.add_argument("--k", default=30.0, type=float, help="Sample-size shrink constant in dynamic score.")
    p.add_argument("--max-rank-shift", default=2, type=int)
    p.add_argument("--min-n-eff", default=8.0, type=float)
    p.add_argument("--frequency", default="weekly", choices=["weekly", "always"])
    p.add_argument("--force", action="store_true")
    p.add_argument("--verbose", action="store_true")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    asof = pd.Timestamp(args.asof_date).normalize() if str(args.asof_date).strip() else pd.Timestamp(date.today()).normalize()
    week_tag = _iso_week_tag(asof)

    out_json = Path(args.out_json).expanduser().resolve()
    exits_csv = Path(args.exits_csv).expanduser().resolve()
    out_json.parent.mkdir(parents=True, exist_ok=True)

    if bool(args.frequency == "weekly") and (not bool(args.force)) and out_json.exists():
        try:
            prior = json.loads(out_json.read_text(encoding="utf-8"))
            if isinstance(prior, dict) and str(prior.get("update_week", "")).strip() == week_tag:
                prev_rows_used = pd.to_numeric(
                    (prior.get("inputs", {}) or {}).get("rows_used"),
                    errors="coerce",
                )
                # If last weekly write had no usable rows, allow same-week retry.
                if np.isfinite(prev_rows_used) and float(prev_rows_used) <= 0.0:
                    if args.verbose:
                        print(
                            f"[v6-priority] retry: prior weekly payload for {week_tag} had rows_used<=0; "
                            "attempting recompute"
                        )
                else:
                    if args.verbose:
                        print(f"[v6-priority] skip: already updated for week {week_tag}")
                    return 0
        except Exception:
            pass

    static_systems = _load_static_systems()
    exits_raw = _load_recent_exits(exits_csv, asof=asof, lookback_days=int(args.lookback_days))
    exits = _filter_known_system_rows(exits_raw, static_systems=static_systems)

    # Do not stamp/lock the week with an empty sample. Keep prior JSON until
    # at least one valid system-attributed exit exists (unless explicitly forced).
    if exits.empty and (not bool(args.force)) and out_json.exists():
        if args.verbose:
            print(
                f"[v6-priority] skip: no valid system-attributed exits in lookback "
                f"(rows_seen={len(exits_raw)}); keeping existing {out_json}"
            )
        return 0

    tbl = _compute_dynamic(
        static_systems=static_systems,
        exits=exits,
        half_life_days=float(args.half_life_days),
        gamma=float(args.gamma),
        k=float(args.k),
        max_rank_shift=int(args.max_rank_shift),
        min_n_eff=float(args.min_n_eff),
    )

    payload = {
        "version": "v6_dynamic_priority_v1",
        "asof_date": str(asof.date()),
        "update_week": week_tag,
        "frequency": str(args.frequency),
        "inputs": {
            "exits_csv": str(exits_csv),
            "lookback_days": int(args.lookback_days),
            "half_life_days": float(args.half_life_days),
            "gamma": float(args.gamma),
            "k": float(args.k),
            "max_rank_shift": int(args.max_rank_shift),
            "min_n_eff": float(args.min_n_eff),
            "rows_seen": int(len(exits_raw)),
            "rows_used": int(len(exits)),
        },
        "priority_overrides": {str(r["system_id"]): int(r["new_priority"]) for _, r in tbl.iterrows()},
        "systems": [
            {
                "system_id": str(r["system_id"]),
                "static_priority": int(r["static_priority"]),
                "new_priority": int(r["new_priority"]),
                "static_rank": int(r["static_rank"]),
                "new_rank": int(r["new_rank"]),
                "n": int(r["n"]),
                "wr_live": float(r["wr_live"]) if np.isfinite(r["wr_live"]) else None,
                "avg_live": float(r["avg_live"]) if np.isfinite(r["avg_live"]) else None,
                "max_win_live": float(r["max_win_live"]) if np.isfinite(r["max_win_live"]) else None,
                "max_loss_live": float(r["max_loss_live"]) if np.isfinite(r["max_loss_live"]) else None,
                "health_live": str(r.get("health_live", "AMBER")),
                "n_eff": float(r["n_eff"]),
                "mu_ew": float(r["mu_ew"]) if np.isfinite(r["mu_ew"]) else None,
                "sigma_ew": float(r["sigma_ew"]) if np.isfinite(r["sigma_ew"]) else None,
                "score_dyn_raw": float(r["score_dyn_raw"]) if np.isfinite(r["score_dyn_raw"]) else None,
                "score_final": float(r["score_final"]) if np.isfinite(r["score_final"]) else None,
                "priority_moved": int(r["priority_moved"]),
            }
            for _, r in tbl.iterrows()
        ],
    }
    out_json.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    if args.verbose:
        moved = int(pd.to_numeric(tbl["priority_moved"], errors="coerce").fillna(0).sum())
        print(
            f"[v6-priority] wrote {out_json} | systems={len(tbl)} | moved={moved} | "
            f"rows_used={len(exits)} | week={week_tag}"
        )
        print(
            "[v6-priority] top ranks:\n"
            + tbl[["system_id", "new_priority", "new_rank", "static_priority", "static_rank", "n", "n_eff", "score_final"]]
            .head(12)
            .to_string(index=False)
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
