# HoneyDew Legacy Direction Model Spec and Notes

## What "Legacy" Means Here

`legacy_direction` is the original structural Step5 directional decision computed before factor model overrides.

It is emitted as:

- `step05__legacy_direction`

and can be selected as final direction when `direction_model=legacy`.

## Where It Is Defined

Current implementation reference:

- `research/models/HoneyDew/STEP5_LIVE_DECISION_MATRIX_AND_DEFAULTS.md`

- `HoneyDew/scripts/step5_entry_trigger.py`

Key resolver behavior:

1. `resolve_direction_model(..., model="legacy")` returns `legacy_direction`.
2. Other model choices (`factor_v1`, `factor_v2`, `factor_v3`, etc.) can override final direction.

## Legacy Direction Construction (high-level)

Legacy direction is built from structural entry conditions around:

1. Breakout/latent candidate logic
2. VWAP trend acceptance
3. Volume/structure checks
4. Bias conflict veto stage

Resulting direction states:

- `LONG`
- `SHORT`
- `BOTH`
- `SKIP`

## Relationship To V1/V2/V3 Artifacts

From historical analysis tables:

1. V1 run snapshot uses `direction_model=FACTOR_V1`; legacy is still stored but not selected as final.
2. V2 run snapshot uses `direction_model=FACTOR_V2`; legacy remains diagnostic.
3. V3 run snapshot also shows `direction_model=FACTOR_V2` in stored rows, while v3 directional stream exists diagnostically.

So "legacy" in these exports is mostly a reference stream unless explicitly chosen as model.

## Why This Matters for V5

V5 uses both streams (`final` and `legacy`) and applies conflict logic:

1. If final vs legacy conflict and legacy is `SHORT`, V5 currently resolves to `SHORT`.

This makes legacy still operationally important even when final model is not set to `legacy`.

## Practical Repro Tip

To run pure legacy-final behavior in backfill/step5, set Step5 direction model to:

- `legacy`

and verify `final_direction` equals `legacy_direction` in output.

