# HoneyDew Long Systems Catalog (v6.1, v6.2, v6.3)

## Scope
- This document lists **all long systems** across versions `v6.1`, `v6.2`, and `v6.3`.
- v6.1 + v6.2 source: [`step5_v6e_system10_gate.py`](/Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/scripts/step5_v6e_system10_gate.py).
- v6.3 source: [`HoneyDew_v6e_Systems_v3_AllRegime_OOS.docx`](/Users/bhimmishra/Downloads/HoneyDew_v6e_Systems_v3_AllRegime_OOS.docx) and extract [`docx_text_clean.txt`](/Users/bhimmishra/code_with_bhim/QuantModels/research/models/HoneyDew/20260309_00/v6_systems_v3_oos_validation_20260309/docx_text_clean.txt).

## Inventory
- v6.1 long systems: **18**
- v6.2 long systems: **15**
- v6.3 long systems: **7**
- Total long systems cataloged: **40**

## v6.1 Long Systems
| System | Name | Scope | Tier | Lane | Conditions (AND) |
|---|---|---|---|---|---|
| `S1` | NEUT|B_LAT ATR Coil | `NEUTRAL` | `ANY` | `B_LATENT` | `v6_atr14` < 0.3 + `v6_rsi_accel` < -3 + `v6_rsi14` < 50 |
| `S2` | NEUT|B_LAT Macro+ATS | `NEUTRAL` | `ANY` | `B_LATENT` | `v6_sma200_slope_20d` > 0.004 + `v6_sma20_dist` < 0.03 + `v6_ats_z` < -0.5 |
| `S3` | NEUT|B_LAT Coil+Trend | `NEUTRAL` | `ANY` | `B_LATENT` | `v6_atr14` < 0.3 + `v6_sma200_slope_20d` > 0.003 + `v6_rsi14` < 50 |
| `S4` | NEUT|A_EXP RSI+ATS | `NEUTRAL` | `ANY` | `A_EXPANDED` | `v6_rsi14` < 60 + `v6_ats_z` < 0.5 + `ret_20d` < 0.18 |
| `S5` | BULL|A_EXP VWAP+ATR | `BULL_LEGACY` | `ANY` | `A_EXPANDED` | `v6_atr14` < 0.8 + `vwap_dist_pct` < 0.03 + `v6_rsi_accel` < 1.5 |
| `S6` | BULL|A_EXP VWAP+ATS | `BULL_LEGACY` | `ANY` | `A_EXPANDED` | `v6_atr14` < 0.8 + `vwap_dist_pct` < 0.03 + `v6_ats_z` < 1 |
| `S7` | BULL|B_LAT Macro+Flat | `BULL_LEGACY` | `ANY` | `B_LATENT` | `v6_sma200_slope_20d` > 0.003 + `v6_sma20_dist` < 0.02 + `ret_20d` < 0.05 |
| `S8` | BULL|B_LAT Macro+ATS | `BULL_LEGACY` | `ANY` | `B_LATENT` | `v6_sma200_slope_20d` > 0.003 + `v6_sma20_dist` < 0.02 + `v6_ats_z` < -0.5 |
| `S9` | BULL|B_LAT Macro+Accel | `BULL_LEGACY` | `ANY` | `B_LATENT` | `v6_sma200_slope_20d` > 0.004 + `v6_sma20_dist` < 0.05 + `v6_rsi_accel` < -3 |
| `S10A` | BULL+PB|B_LAT Coil | `BULL_PB` | `ANY` | `B_LATENT` | `v6_sma20_dist` < 0.015 + `v6_sma200_slope_20d` > 0.003 + `v6_atr14` < 0.3 |
| `S10B` | BULL+PB|B_LAT Accel | `BULL_PB` | `ANY` | `B_LATENT` | `v6_sma20_dist` < 0.02 + `v6_sma200_slope_20d` > 0.004 + `v6_rsi_accel` < -1.5 |
| `S10C` | PB|B_LAT ATS Rising | `PB_ONLY` | `ANY` | `B_LATENT` | `v6_sma20_dist` < 0.015 + `v6_ats_z` < 0.5 + `v6_ats_z_slope_4w` > 0.5 |
| `S10D` | PB|B_LAT Coil Special | `PB_ONLY` | `ANY` | `B_LATENT` | `v6_sma20_dist` < 0.02 + `v6_sma200_slope_20d` > 0.003 + `ret_20d` < 0.05 |
| `S10E` | PB|B_LAT Macro+ATR | `PB_ONLY` | `ANY` | `B_LATENT` | `v6_sma20_dist` < 0.015 + `v6_sma200_slope_20d` > 0.002 + `v6_atr14` < 0.8 |
| `S10F` | B_LAT T-Stat Oversold | `ANY_NON_BEAR` | `ANY` | `B_LATENT` | `v6_tstat` < -1.5 + `v6_rsi_slope` < -1 + `v6_sma200_slope_20d` > 0.002 |
| `S10G` | B_LAT 5d Mom Reversal | `ANY_NON_BEAR` | `ANY` | `B_LATENT` | `v6_mom_5d` < -0.03 + `v6_sma20_dist` < 0.03 + `v6_sma200_slope_20d` > 0.004 |
| `S10H` | B_LAT Deep RSI Coil | `ANY_NON_BEAR` | `ANY` | `B_LATENT` | `v6_rsi_accel` < -3 + `v6_rsi14` < 48 + `v6_atr14` < 0.3 |
| `S10I` | B_LAT ATS Surge+Slope | `ANY_NON_BEAR` | `ANY` | `B_LATENT` | `v6_rsi_slope` < -0.5 + `v6_sma200_slope_20d` > 0.004 + `v6_ats_z_slope_4w` > 1 |

## v6.2 Long Systems
| System | Name | Scope | Tier | Lane | Conditions (AND) |
|---|---|---|---|---|---|
| `N1` | V62 NEUT T2 B_LAT ATR Coil | `NEUTRAL` | `T2` | `B_LATENT` | `v6_rsi14` < 50 + `v6_rsi_accel` < -2 + `v6_atr14` < 0.3 |
| `N2` | V62 NEUT T2 B_LAT Macro+VWAP | `NEUTRAL` | `T2` | `B_LATENT` | `v6_rsi14` < 50 + `v6_sma200_slope_20d` > 0.005 + `vwap_dist_pct` < 0.01 |
| `N3` | V62 NEUT T2 B_LAT Quiet Drift | `NEUTRAL` | `T2` | `B_LATENT` | `v6_rsi14` < 42 + `v6_vwap_dist_atr` < 0.5 + `v6_ats_quiet_streak_weeks` > 7 |
| `N4` | V62 NEUT T2 B_LAT Deep MeanRevert | `NEUTRAL` | `T2` | `B_LATENT` | `v6_rsi_accel` < -2 + `v6_ats_z` < -1 + `v6_price_vs_52w_high` < 0.8 |
| `B1` | V62 BULL T2 B_LAT Oversold ATS | `BULL_STRICT` | `T2` | `B_LATENT` | `v6_rsi14` < 50 + `v6_rsi_accel` < -3 + `v6_ats_z` < -0.5 |
| `B2` | V62 BULL T2 B_LAT Trend Pullback | `BULL_STRICT` | `T2` | `B_LATENT` | `v6_rsi14` < 52 + `v6_sma20_dist` < 0.02 + `v6_sma200_slope_20d` > 0.003 |
| `B3` | V62 BULL T2 B_LAT Tstat Oversold | `BULL_STRICT` | `T2` | `B_LATENT` | `v6_rsi14` < 58 + `v6_sma200_slope_20d` > 0.004 + `v6_tstat_5` < -1 |
| `P1` | V62 PEAK T2 B_LAT Coil | `PB_ONLY` | `T2` | `B_LATENT` | `v6_rsi14` < 52 + `v6_sma20_dist` < 0.015 + `v6_sma200_slope_20d` > 0.003 |
| `P2` | V62 PEAK T2 B_LAT Tight Coil | `PB_ONLY` | `T2` | `B_LATENT` | `v6_rsi14` < 50 + `v6_sma20_dist` < 0.01 + `v6_price_vs_52w_high` < 0.85 |
| `QS1` | V62 NEUT T2 B_LAT Quiet Special | `NEUTRAL` | `T2` | `B_LATENT` | `v6_rsi14` < 45 + `v6_atr14` < 0.2 + `v6_ats_quiet_streak_weeks` > 4 |
| `M1` | V62 BULL T1 MID Momentum | `BULL_STRICT` | `T1` | `MID` | `v6_rsi_accel` < -1.5 + `ret_20d` < 0.1 + `v6_ats_z_slope_4w` > 0 |
| `T1B1` | V62 BULL T1 B_LAT Deep Coil | `BULL_STRICT` | `T1` | `B_LATENT` | `v6_rsi_accel` < -3 + `v6_rsi_slope` < -1 + `v6_ats_quiet_streak_weeks` > 4 |
| `T1B2` | V62 BULL T1 B_LAT Compression+Tstat | `BULL_STRICT` | `T1` | `B_LATENT` | `v6_rsi_accel` < -1.5 + `v6_compression_score` < 3 + `v6_tstat_5` < -0.5 |
| `A1` | V62 NEUT T1 A_EXP RSI Transition | `NEUTRAL` | `T1` | `A_EXPANDED` | `v6_rsi_accel` < -1.5 + `v6_rsi_slope` < 0 + `v6_ats_z_slope_4w` > 0 |
| `A2` | V62 NEUT T2 A_EXP ATS Lift | `NEUTRAL` | `T2` | `A_EXPANDED` | `v6_sma20_dist` < 0.05 + `v6_ats_z` < 0.5 + `v6_ats_z_slope_4w` > 1 |

## v6.3 Long Systems
| System | Name | Scope | Tier | Lane | Conditions (AND) |
|---|---|---|---|---|---|
| `BL1` | BEAR T2 B_LAT — RSI Slide + Not Extended | `BEAR` | `T2` | `B_LATENT` | `v6_rsi_slope` < -1 + `ret_60d` > 0 + `dd_52w` > -0.3 |
| `BL2` | BEAR T2 A_EXP — Golden Cross + Quiet ATS | `BEAR` | `T2` | `A_EXPANDED` | `sma50_vs_200` > 0 + `ats_z` < 0.5 + `ret_60d` > -0.1 |
| `BL3` | BEAR BL — Steep RSI Decline + Shallow DD | `BEAR` | `ANY` | `B_LATENT` | `v6_rsi_slope` < -1.5 + `ret_60d` > 0 + `dd_52w` > -0.2 |
| `BB1` | BULL T2 BL — Decel + Tight MA + Macro Up | `BULL` | `T2` | `B_LATENT` | `v6_rsi_accel` < -1.5 + `sma20_dist` < 0.02 + `sma200_slope_20d` > 0.004 |
| `BB2` | BULL T2 BL — RSI50 + Ultra-Tight + ATS Rising | `BULL` | `T2` | `B_LATENT` | `rsi14` < 50 + `sma20_dist` < 0.015 + `ats_z_slope_4w` > 0 |
| `BB3` | BULL T2 BL — RSI50 + Tight + Off 52w High | `BULL` | `T2` | `B_LATENT` | `rsi14` < 50 + `sma20_dist` < 0.015 + `price_vs_52w_high` < 0.75 |
| `BT1` | BULL T1 MID — RSI Decel + Not Extended + VolP | `BULL` | `T1` | `MID` | `v6_rsi_accel` < -1.5 + `ret_20d` < 0.1 + `vol_persist_60d` > 0.8 |

## Similarity Notes (v6.3 vs existing v6.1/v6.2 long systems)

### Quick Take
- `BB3` is a near-carry from `P2` (same 3 feature families: RSI14, SMA20-distance, 52w-high distance).
- `BT1` is a partial carry from `M1` (shares RSI-accel + ret20; replaces ATS-z-slope with vol persistence).
- `BB1` and `BB2` are partial carries of the BULL pullback family (`B2`/`P1`/`S10B` lineage).
- `BL1`, `BL2`, `BL3` are new BEAR-long structures (not present in v6.1/v6.2 long rulebook).

### System-by-System Mapping
#### `BL1` — New (no strong overlap with v6.1/v6.2 long set)
- v6.3 feature family keys: `dd_52w`, `ret_60d`, `rsi_slope`
- Closest: `A1` (v6.2, scope `NEUTRAL`, tier `T1`, lane `A_EXPANDED`) | overlap `1/3`, Jaccard `0.20` | keys: `ats_z_slope_4w`, `rsi_accel`, `rsi_slope`
- Closest: `S10F` (v6.1, scope `ANY_NON_BEAR`, tier `ANY`, lane `B_LATENT`) | overlap `1/3`, Jaccard `0.20` | keys: `rsi_slope`, `sma200_slope_20d`, `tstat`
- Closest: `S10I` (v6.1, scope `ANY_NON_BEAR`, tier `ANY`, lane `B_LATENT`) | overlap `1/3`, Jaccard `0.20` | keys: `ats_z_slope_4w`, `rsi_slope`, `sma200_slope_20d`
#### `BL2` — New (no strong overlap with v6.1/v6.2 long set)
- v6.3 feature family keys: `ats_z`, `ret_60d`, `sma50_vs_200`
- Closest: `A2` (v6.2, scope `NEUTRAL`, tier `T2`, lane `A_EXPANDED`) | overlap `1/3`, Jaccard `0.20` | keys: `ats_z`, `ats_z_slope_4w`, `sma20_dist`
- Closest: `B1` (v6.2, scope `BULL_STRICT`, tier `T2`, lane `B_LATENT`) | overlap `1/3`, Jaccard `0.20` | keys: `ats_z`, `rsi14`, `rsi_accel`
- Closest: `N4` (v6.2, scope `NEUTRAL`, tier `T2`, lane `B_LATENT`) | overlap `1/3`, Jaccard `0.20` | keys: `ats_z`, `price_vs_52w_high`, `rsi_accel`
#### `BL3` — New (no strong overlap with v6.1/v6.2 long set)
- v6.3 feature family keys: `dd_52w`, `ret_60d`, `rsi_slope`
- Closest: `A1` (v6.2, scope `NEUTRAL`, tier `T1`, lane `A_EXPANDED`) | overlap `1/3`, Jaccard `0.20` | keys: `ats_z_slope_4w`, `rsi_accel`, `rsi_slope`
- Closest: `S10F` (v6.1, scope `ANY_NON_BEAR`, tier `ANY`, lane `B_LATENT`) | overlap `1/3`, Jaccard `0.20` | keys: `rsi_slope`, `sma200_slope_20d`, `tstat`
- Closest: `S10I` (v6.1, scope `ANY_NON_BEAR`, tier `ANY`, lane `B_LATENT`) | overlap `1/3`, Jaccard `0.20` | keys: `ats_z_slope_4w`, `rsi_slope`, `sma200_slope_20d`
#### `BB1` — Near-exact carry-over (same 3 feature families; thresholds/scope differ)
- v6.3 feature family keys: `rsi_accel`, `sma200_slope_20d`, `sma20_dist`
- Closest: `S10B` (v6.1, scope `BULL_PB`, tier `ANY`, lane `B_LATENT`) | overlap `3/3`, Jaccard `1.00` | keys: `rsi_accel`, `sma200_slope_20d`, `sma20_dist`
- Closest: `S9` (v6.1, scope `BULL_LEGACY`, tier `ANY`, lane `B_LATENT`) | overlap `3/3`, Jaccard `1.00` | keys: `rsi_accel`, `sma200_slope_20d`, `sma20_dist`
- Closest: `B2` (v6.2, scope `BULL_STRICT`, tier `T2`, lane `B_LATENT`) | overlap `2/3`, Jaccard `0.50` | keys: `rsi14`, `sma200_slope_20d`, `sma20_dist`
#### `BB2` — Partial overlap (2/3 feature families overlap)
- v6.3 feature family keys: `ats_z_slope_4w`, `rsi14`, `sma20_dist`
- Closest: `A2` (v6.2, scope `NEUTRAL`, tier `T2`, lane `A_EXPANDED`) | overlap `2/3`, Jaccard `0.50` | keys: `ats_z`, `ats_z_slope_4w`, `sma20_dist`
- Closest: `B2` (v6.2, scope `BULL_STRICT`, tier `T2`, lane `B_LATENT`) | overlap `2/3`, Jaccard `0.50` | keys: `rsi14`, `sma200_slope_20d`, `sma20_dist`
- Closest: `P1` (v6.2, scope `PB_ONLY`, tier `T2`, lane `B_LATENT`) | overlap `2/3`, Jaccard `0.50` | keys: `rsi14`, `sma200_slope_20d`, `sma20_dist`
#### `BB3` — Near-exact carry-over (same 3 feature families; thresholds/scope differ)
- v6.3 feature family keys: `price_vs_52w_high`, `rsi14`, `sma20_dist`
- Closest: `P2` (v6.2, scope `PB_ONLY`, tier `T2`, lane `B_LATENT`) | overlap `3/3`, Jaccard `1.00` | keys: `price_vs_52w_high`, `rsi14`, `sma20_dist`
- Closest: `B2` (v6.2, scope `BULL_STRICT`, tier `T2`, lane `B_LATENT`) | overlap `2/3`, Jaccard `0.50` | keys: `rsi14`, `sma200_slope_20d`, `sma20_dist`
- Closest: `P1` (v6.2, scope `PB_ONLY`, tier `T2`, lane `B_LATENT`) | overlap `2/3`, Jaccard `0.50` | keys: `rsi14`, `sma200_slope_20d`, `sma20_dist`
#### `BT1` — Partial overlap (2/3 feature families overlap)
- v6.3 feature family keys: `ret_20d`, `rsi_accel`, `vol_persist_60d`
- Closest: `M1` (v6.2, scope `BULL_STRICT`, tier `T1`, lane `MID`) | overlap `2/3`, Jaccard `0.50` | keys: `ats_z_slope_4w`, `ret_20d`, `rsi_accel`
- Closest: `A1` (v6.2, scope `NEUTRAL`, tier `T1`, lane `A_EXPANDED`) | overlap `1/3`, Jaccard `0.20` | keys: `ats_z_slope_4w`, `rsi_accel`, `rsi_slope`
- Closest: `B1` (v6.2, scope `BULL_STRICT`, tier `T2`, lane `B_LATENT`) | overlap `1/3`, Jaccard `0.20` | keys: `ats_z`, `rsi14`, `rsi_accel`
