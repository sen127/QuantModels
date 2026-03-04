# HoneyDew Composite Direction Models Spec and Notes

## Source
Live implementation source:

- `HoneyDew/scripts/step5_entry_trigger.py`

Primary function:

- `resolve_direction_model(...)`

## Composite Models Covered

This doc covers resolver modes that combine multiple model streams:

1. `factor_v3_long_v2mid_short`
2. `factor_v4_tight`
3. `hybrid` / `hybrid_v1`
4. `hybrid_v2`
5. `long_v1_short_v2`

## Side-composition behavior

### `factor_v3_long_v2mid_short`

- LONG side comes from `factor_v3_direction`
- SHORT side comes from `factor_v2_direction`
- Output can be `LONG`, `SHORT`, `BOTH`, or `SKIP`

### `factor_v4_tight`

- In the current resolver implementation, it uses the same side-composition block as `factor_v3_long_v2mid_short`:
  - LONG from `factor_v3_direction`
  - SHORT from `factor_v2_direction`

Important code-level note:

- `FACTOR_V4_TIGHT_*` constants and `_factor_v4_tight_oversold_checks(...)` are defined in file, but there is no active call path to that helper in current `step5_entry_trigger.py`.
- So behavior in live resolver is currently composition-equivalent to `factor_v3_long_v2mid_short`.

## Intersection behavior

### `hybrid` / `hybrid_v1`

- Takes directional intersection of legacy and factor-v1 sets:
  - `intersection(legacy_direction, factor_direction)`
- Returns `LONG`/`SHORT`/`BOTH`/`SKIP` from intersection result

### `hybrid_v2`

- Takes directional intersection of legacy and factor-v2 sets:
  - `intersection(legacy_direction, factor_v2_direction)`

## Split-source behavior

### `long_v1_short_v2`

- LONG eligibility from factor-v1 stream
- SHORT eligibility from factor-v2 stream
- Combines sides into final direction state

## Practical implications

1. Composite modes can reduce noise by requiring agreement (`hybrid*`) or by selecting stronger side-specialists (`long_v1_short_v2`, `factor_v3_long_v2mid_short`).
2. `factor_v4_tight` naming implies extra tightening, but current resolver behavior should be treated as equivalent to v3-long/v2-short composition unless the oversold helper is wired into active decision flow.
3. If strict v4-tight behavior is desired, verify and implement explicit invocation of `_factor_v4_tight_oversold_checks(...)` in live direction decision path.

