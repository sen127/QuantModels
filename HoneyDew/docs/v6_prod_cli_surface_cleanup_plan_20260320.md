# HoneyDew v6 Prod CLI Surface Cleanup Plan (2026-03-20)

## Objective
Reduce orchestration and CLI complexity across the HoneyDew production pipeline (Step1 -> Step114) without changing model logic, scoring formulas, thresholds, regime math, or signal outcomes.

This plan focuses on:
- removing deprecated/no-op switches,
- collapsing duplicated orchestration branches,
- shrinking output/file fanout,
- preserving research/backfill capability with explicit modes.

## Scope
Included runtime surface:
- `HoneyDew/scripts/run_all.sh`
- `HoneyDew/scripts/step1_ats_anomaly.py`
- `HoneyDew/scripts/step2_liquidity_vol.py`
- `HoneyDew/scripts/step3_vwap_behavior.py`
- `HoneyDew/scripts/step4_market_regime.py`
- `HoneyDew/scripts/step5_entry_trigger.py`
- `HoneyDew/scripts/step5_v6e_system10_gate.py`
- `HoneyDew/scripts/step5b_enrich_universe.py`
- `HoneyDew/scripts/step6_risk_invalidation.py`
- `HoneyDew/scripts/step7_rank_allocator.py`
- `HoneyDew/scripts/step7_core_recheck.py`
- `HoneyDew/scripts/step97_hd_download_options.py`
- `HoneyDew/scripts/step98_hd_options_scan.py`
- `HoneyDew/scripts/step99_gamma_gate.py`
- `HoneyDew/scripts/step114_dual_sniper_engine.py`
- `HoneyDew/scripts/tools/run_backfill.py`

## Current State (Audit Snapshot)
### CLI surface size
Approximate `add_argument(...)` counts:
- `step1_ats_anomaly.py`: 23
- `step2_liquidity_vol.py`: 28
- `step3_vwap_behavior.py`: 27
- `step4_market_regime.py`: 25
- `step5_entry_trigger.py`: 71
- `step5_v6e_system10_gate.py`: 16
- `step5b_enrich_universe.py`: 17
- `step6_risk_invalidation.py`: 25
- `step7_rank_allocator.py`: 26
- `step7_core_recheck.py`: 19
- `step97_hd_download_options.py`: 51
- `step98_hd_options_scan.py`: 24
- `step99_gamma_gate.py`: 41
- `step114_dual_sniper_engine.py`: 16

Total across active runtime scripts: **409 CLI args**.

### run_all env surface
`run_all.sh` currently defines ~69 defaultable env vars, including compatibility/deprecated knobs.

### Known deprecated/no-op options
1. `step1_ats_anomaly.py`
- `--no-bootstrap-db-from-files` (deprecated no-op)
- `--pct-anomaly-min-z` (deprecated compatibility)

2. `step4_market_regime.py`
- `--cache-dir` (deprecated)

3. `step97_hd_download_options.py`
- `--refresh-days` (deprecated/ignored)

4. `step98_hd_options_scan.py`
- `--options-snapshot` (deprecated)
- `--intraday-file` (deprecated)
- `--intraday-provider` (deprecated)
- `--daily-root` (deprecated)

### Current complexity multipliers
1. Dual sniper orchestration branch in `run_all.sh`:
- `SNIPER_ORCH_MODE=legacy|unified` path split.

2. Backfill still able to emit v6 aux artifacts by default:
- `run_backfill.py` step5 v6 gate call does not force `--no-aux-outputs`.

3. Compatibility env aliases in `run_all.sh`:
- `RUN_STEP5_V6_AUX_OUTPUTS` retained as deprecated key.
- old `RUN_CORE_MINIMAL_OUTPUTS` compatibility path retained.

## Cleanup Backlog (Implementation Later)

## Phase A - Immediate, low risk (no signal logic changes)
1. Remove deprecated/no-op CLI options from parser surfaces:
- Step1: remove `--no-bootstrap-db-from-files`, `--pct-anomaly-min-z`
- Step4: remove `--cache-dir`
- Step97: remove `--refresh-days`
- Step98: remove `--options-snapshot`, `--intraday-file`, `--intraday-provider`, `--daily-root`

2. Remove dead compatibility env keys in `run_all.sh` after transition window:
- remove `RUN_STEP5_V6_AUX_OUTPUTS`
- remove compatibility aliasing via `RUN_CORE_MINIMAL_OUTPUTS`
- keep only `RUN_CORE_OUTPUT_MODE` (`0=lean`, `1=full`)

3. Backfill output hygiene:
- force `--no-aux-outputs --prod-minimal` on `step5_v6e_system10_gate.py` calls in `run_backfill.py`.

## Phase B - Moderate risk (orchestration simplification)
1. Collapse sniper orchestration to one mode in prod:
- choose one path (legacy or unified), remove alternate branch from prod runner.

2. Make step-level profile constants explicit:
- move large fixed parameter packs in `run_all.sh` into one profile map per tier (T1/T2) to reduce duplicated flags.

## Phase C - Optional research/prod split hardening
1. Keep rich CLI in research branch (`v6-main`),
2. expose constrained production wrapper in `v6-prod`.

## Safety Rules (Non-negotiable)
1. Do not change:
- long/short system conditions,
- direction formulas,
- threshold values,
- ranking/prioritization formulas,
- Step7 sizing math.

2. Every phase requires parity checks on fixed dates:
- Step5 v6 combined row counts,
- `signal_key` sets,
- `v6_system_id` assignments,
- Step7 orders/trade-sheet equivalence (except intentionally removed files).

3. Abort and rollback if non-approved drift appears.

## Expected Benefit
1. Primary: lower operational complexity and maintenance risk.
2. Secondary: modest I/O/runtime improvement from fewer files/branches.
3. Note: major runtime wins still depend on compute/API hot paths (Step2/3/5 and intraday options pipeline), not argument parsing alone.

## Execution Status
Planned only. No additional cleanup implementation from this plan has been applied yet.
