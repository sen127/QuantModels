# Step114 Operator Runbook

## 1) Run Commands
Live run (default config):
```bash
python3 /Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/scripts/step114_dual_sniper_engine.py \
  --mode live \
  --snapshot-file /Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/data/gates/step99/latest_snap.parquet
```

Force execution mode:
```bash
python3 /Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/scripts/step114_dual_sniper_engine.py \
  --mode live \
  --execution-mode BOTH
```

Replay validation matrix:
```bash
python3 /Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/scripts/step114_dual_sniper_engine.py \
  --mode replay \
  --replay-glob 'HoneyDew/data/gates/step99/*/snap_*.parquet' \
  --output-root /Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/data/backtests/step114/step114_replay_v1
```

Current validated replay artifact:
- `/Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/data/backtests/step114/step114_replay_v1/replay/replay_summary.csv`

## 2) Daily Read Order
1. `reports/latest_summary.json`
2. `signals/latest_actions.csv`
3. `signals/latest_candidates.csv` (look at `signal_state`, `candidate_reason`, `side_score`, `confirm_count`)
4. `state/active_positions.csv`

## 3) Key Columns to Interpret
From `latest_candidates.csv`:
- `side`, `side_score`, `enter_threshold`
- `hard_gate_pass`, `candidate_pass`, `candidate_reason`
- `confirm_count`, `signal_state`
- `gex_component`, `flow_component`, `trend_component`, `clearance_component`, `gravity_component`

From `active_positions.csv`:
- `entry_price`, `last_price`, `last_redd`, `peak_redd`, `age_bdays`, `last_score`

From `exits.csv`:
- `exit_reason`, `redd`, `pnl_usd`, `age_bdays`

## 4) Exit Reason Taxonomy
- `kill_day5_redd_negative`: day-5+ losing trade.
- `peak_reversal`: gave back more than trailing threshold from peak.
- `time_stop_20`: reached max hold window.
- `replace_upgrade`: replaced by stronger confirmed candidate.
- `side_flip`: opposite side confirmation became stronger.

## 5) Troubleshooting
No entries:
- Check `confirmed_total` in `latest_summary.json`.
- If confirmed is `0`, review `candidate_reason` in candidates.
- Most common blockers: `gamma_core_invalid`, `below_enter_threshold`, `insufficient_clearance`.

Too many exits:
- Inspect `exits.csv` reason distribution.
- If mostly `peak_reversal`, trailing threshold may be too tight.
- If mostly day-5 kill, entry quality is weak; review gate floors and confirmation behavior.

Signal drift concerns:
- Run replay matrix and compare `replay_summary.csv` across `LONG_ONLY`, `SHORT_ONLY`, `BOTH`.
- Verify component distributions in `decision_tape.csv` before changing thresholds.

## 6) Non-Destructive Data Policy
Step114 does not delete historical tape/ledger data.
- Active live decision uses recent window (20 business days).
- Archive/history remains available for AI and post-trade analytics.
