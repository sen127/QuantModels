# HoneyDew Testing Documentation Hub

This folder is the single place for:
- What tests we run.
- Why each test exists.
- Which parameter combinations and cohorts are evaluated.
- Where run outputs and diagnostics are stored.
- What changed over time.

## Primary Documents
- `test_methodology.md` - test taxonomy, objectives, pass/fail rules.
- `test_matrix_gamma.md` - gamma-focused test combinations and experiment matrix.
- `artifacts_index.md` - canonical output paths and what each file means.
- `../../../docs/changelog/2026/` - canonical combined changelog location.
- `reports/` - copied patch reports (Step97/98/99/100 updates).

## Scope
Covers the Step97 -> Step98 -> Step99 -> Step102 pipeline and phase backtests (primarily `phase_6m`).

## Rule
All new test protocols or major diagnostic updates should be added here first, then executed.
