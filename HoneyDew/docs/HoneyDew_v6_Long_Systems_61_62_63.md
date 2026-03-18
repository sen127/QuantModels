# HoneyDew v6 Systems Catalog (Long + Short + Conversion)

Last reviewed: 2026-03-18  
Source of truth: `HoneyDew/scripts/step5_v6e_system10_gate.py`.

## 1) Runtime Truth
Current prod gate behavior:
1. Long rules loaded as union of `v6.1 + v6.2 + v6.3`.
2. Short suite selected by `--short-suite`.
3. `run_all.sh` default sets `STEP5_V6_SHORT_SUITE=v6.3hybrid`.
4. Dynamic priority overrides optionally applied from `config/v6_dynamic_priority.json`.

## 2) Inventory
1. Long systems: 36 total
   - v6.1: 18
   - v6.2: 15
   - v6.3: 3
2. Short systems:
   - v6.1 fallback: 8
   - v6.2: 15
   - v6.3 additions: 2 (`SN1`, `SN4`)
3. Short-to-long conversion pseudo-system: 1 (`S2_SHORT_TO_LONG`)

## 3) Long Systems

### 3.1 v6.1 Long (18)
| System | Scope | Tier | Lane | Conditions (AND) |
|---|---|---|---|---|
| `S1` | `NEUTRAL` | `ANY` | `B_LATENT` | `v6_atr14 < 0.30` and `v6_rsi_accel < -3.0` and `v6_rsi14 < 50.0` |
| `S2` | `NEUTRAL` | `ANY` | `B_LATENT` | `v6_sma200_slope_20d > 0.004` and `v6_sma20_dist < 0.03` and `v6_ats_z < -0.5` |
| `S3` | `NEUTRAL` | `ANY` | `B_LATENT` | `v6_atr14 < 0.30` and `v6_sma200_slope_20d > 0.003` and `v6_rsi14 < 50.0` |
| `S4` | `NEUTRAL` | `ANY` | `A_EXPANDED` | `v6_rsi14 < 60.0` and `v6_ats_z < 0.5` and `ret_20d < 0.18` |
| `S5` | `BULL_LEGACY` | `ANY` | `A_EXPANDED` | `v6_atr14 < 0.80` and `vwap_dist_pct < 0.03` and `v6_rsi_accel < 1.5` |
| `S6` | `BULL_LEGACY` | `ANY` | `A_EXPANDED` | `v6_atr14 < 0.80` and `vwap_dist_pct < 0.03` and `v6_ats_z < 1.0` |
| `S7` | `BULL_LEGACY` | `ANY` | `B_LATENT` | `v6_sma200_slope_20d > 0.003` and `v6_sma20_dist < 0.02` and `ret_20d < 0.05` |
| `S8` | `BULL_LEGACY` | `ANY` | `B_LATENT` | `v6_sma200_slope_20d > 0.003` and `v6_sma20_dist < 0.02` and `v6_ats_z < -0.5` |
| `S9` | `BULL_LEGACY` | `ANY` | `B_LATENT` | `v6_sma200_slope_20d > 0.004` and `v6_sma20_dist < 0.05` and `v6_rsi_accel < -3.0` |
| `S10A` | `BULL_PB` | `ANY` | `B_LATENT` | `v6_sma20_dist < 0.015` and `v6_sma200_slope_20d > 0.003` and `v6_atr14 < 0.30` |
| `S10B` | `BULL_PB` | `ANY` | `B_LATENT` | `v6_sma20_dist < 0.02` and `v6_sma200_slope_20d > 0.004` and `v6_rsi_accel < -1.5` |
| `S10C` | `PB_ONLY` | `ANY` | `B_LATENT` | `v6_sma20_dist < 0.015` and `v6_ats_z < 0.5` and `v6_ats_z_slope_4w > 0.5` |
| `S10D` | `PB_ONLY` | `ANY` | `B_LATENT` | `v6_sma20_dist < 0.02` and `v6_sma200_slope_20d > 0.003` and `ret_20d < 0.05` |
| `S10E` | `PB_ONLY` | `ANY` | `B_LATENT` | `v6_sma20_dist < 0.015` and `v6_sma200_slope_20d > 0.002` and `v6_atr14 < 0.80` |
| `S10F` | `ANY_NON_BEAR` | `ANY` | `B_LATENT` | `v6_tstat < -1.5` and `v6_rsi_slope < -1.0` and `v6_sma200_slope_20d > 0.002` |
| `S10G` | `ANY_NON_BEAR` | `ANY` | `B_LATENT` | `v6_mom_5d < -0.03` and `v6_sma20_dist < 0.03` and `v6_sma200_slope_20d > 0.004` |
| `S10H` | `ANY_NON_BEAR` | `ANY` | `B_LATENT` | `v6_rsi_accel < -3.0` and `v6_rsi14 < 48.0` and `v6_atr14 < 0.30` |
| `S10I` | `ANY_NON_BEAR` | `ANY` | `B_LATENT` | `v6_rsi_slope < -0.5` and `v6_sma200_slope_20d > 0.004` and `v6_ats_z_slope_4w > 1.0` |

### 3.2 v6.2 Long (15)
| System | Scope | Tier | Lane | Conditions (AND) |
|---|---|---|---|---|
| `N1` | `NEUTRAL` | `T2` | `B_LATENT` | `v6_rsi14 < 50.0` and `v6_rsi_accel < -2.0` and `v6_atr14 < 0.30` |
| `N2` | `NEUTRAL` | `T2` | `B_LATENT` | `v6_rsi14 < 50.0` and `v6_sma200_slope_20d > 0.005` and `vwap_dist_pct < 0.01` |
| `N3` | `NEUTRAL` | `T2` | `B_LATENT` | `v6_rsi14 < 42.0` and `v6_vwap_dist_atr < 0.50` and `v6_ats_quiet_streak_weeks > 7.0` |
| `N4` | `NEUTRAL` | `T2` | `B_LATENT` | `v6_rsi_accel < -2.0` and `v6_ats_z < -1.0` and `v6_price_vs_52w_high < 0.80` |
| `B1` | `BULL_STRICT` | `T2` | `B_LATENT` | `v6_rsi14 < 50.0` and `v6_rsi_accel < -3.0` and `v6_ats_z < -0.5` |
| `B2` | `BULL_STRICT` | `T2` | `B_LATENT` | `v6_rsi14 < 52.0` and `v6_sma20_dist < 0.02` and `v6_sma200_slope_20d > 0.003` |
| `B3` | `BULL_STRICT` | `T2` | `B_LATENT` | `v6_rsi14 < 58.0` and `v6_sma200_slope_20d > 0.004` and `v6_tstat_5 < -1.0` |
| `P1` | `PB_ONLY` | `T2` | `B_LATENT` | `v6_rsi14 < 52.0` and `v6_sma20_dist < 0.015` and `v6_sma200_slope_20d > 0.003` |
| `P2` | `PB_ONLY` | `T2` | `B_LATENT` | `v6_rsi14 < 50.0` and `v6_sma20_dist < 0.01` and `v6_price_vs_52w_high < 0.85` |
| `QS1` | `NEUTRAL` | `T2` | `B_LATENT` | `v6_rsi14 < 45.0` and `v6_atr14 < 0.20` and `v6_ats_quiet_streak_weeks > 4.0` |
| `M1` | `BULL_STRICT` | `T1` | `MID` | `v6_rsi_accel < -1.5` and `ret_20d < 0.10` and `v6_ats_z_slope_4w > 0.0` |
| `T1B1` | `BULL_STRICT` | `T1` | `B_LATENT` | `v6_rsi_accel < -3.0` and `v6_rsi_slope < -1.0` and `v6_ats_quiet_streak_weeks > 4.0` |
| `T1B2` | `BULL_STRICT` | `T1` | `B_LATENT` | `v6_rsi_accel < -1.5` and `v6_compression_score < 3.0` and `v6_tstat_5 < -0.5` |
| `A1` | `NEUTRAL` | `T1` | `A_EXPANDED` | `v6_rsi_accel < -1.5` and `v6_rsi_slope < 0.0` and `v6_ats_z_slope_4w > 0.0` |
| `A2` | `NEUTRAL` | `T2` | `A_EXPANDED` | `v6_sma20_dist < 0.05` and `v6_ats_z < 0.5` and `v6_ats_z_slope_4w > 1.0` |

### 3.3 v6.3 Long (3)
| System | Scope | Tier | Lane | Conditions (AND) |
|---|---|---|---|---|
| `BL1` | `BEAR` | `T2` | `B_LATENT` | `v6_rsi_slope < -1.0` and `ret_60d > 0.0` and `v6_dd_52w > -0.30` |
| `BL2` | `BEAR` | `T2` | `A_EXPANDED` | `v6_sma50_vs_200 > 0.0` and `v6_ats_z < 0.5` and `ret_60d > -0.10` |
| `BL3` | `BEAR` | `ANY` | `B_LATENT` | `v6_rsi_slope < -1.5` and `ret_60d > 0.0` and `v6_dd_52w > -0.20` |

## 4) Short Systems

### 4.1 v6.1 Short (fallback suite, 8)
| System | Scope | Tier | Lane | Conditions (AND) |
|---|---|---|---|---|
| `SHS1` | `BULL` | `ANY` | `B_LATENT` | `v6_ats_pct_off_peak_12w > 0.8` and `v6_ats_z > 1.0` and `ret_20d < -0.15` |
| `SHS2` | `BULL` | `ANY` | `B_LATENT` | `v6_ats_pct_off_peak_12w > 0.8` and `v6_sma200_slope_20d < -0.002` and `v6_sma50_dist < -0.12` |
| `SHS3` | `BULL` | `ANY` | `B_LATENT` | `v6_ats_z > 2.0` and `v6_sma50_vs_200 < -0.1` and `v6_sma20_dist < -0.08` |
| `SHS4` | `BULL` | `ANY` | `B_LATENT` | `v6_ats_pct_off_peak_12w > 0.7` and `v6_ats_z > 1.0` and `ret_20d < -0.15` |
| `SHS5` | `BULL` | `ANY` | `MID` | `v6_compression_score < 8.0` and `v6_ats_pct_off_peak_12w > 0.6` and `v6_mom_5d > 0.02` |
| `SHS6` | `BULL` | `ANY` | `MID` | `v6_compression_score < 10.0` and `v6_ats_pct_off_peak_12w > 0.5` and `v6_tstat > 0.5` |
| `SHS7` | `BULL` | `ANY` | `MID` | `v6_ats_pct_off_peak_12w > 0.8` and `v6_ats_z > 1.0` and `v6_sma200_slope_20d < 0.0` |
| `SHS8` | `BULL` | `ANY` | `MID` | `v6_ats_pct_off_peak_12w > 0.8` and `v6_ats_z > 1.0` and `ret_20d < -0.15` |

### 4.2 v6.2 Short (15)
| System | Scope | Tier | Lane | Conditions (AND) |
|---|---|---|---|---|
| `SS2_S1` | `BULL` | `T1` | `B_LATENT` | `v6_atr14 < 2.0` and `v6_sma20_dist < -0.10` and `v6_sma50_vs_200 < -0.10` |
| `SS2_S2` | `BULL` | `T1` | `B_LATENT` | `ret_20d < -0.15` and `v6_ats_z > 1.0` and `v6_ats_pct_off_peak_12w > 0.80` |
| `SS2_S3` | `BULL` | `T1` | `B_LATENT` | `v6_atr14 < 2.0` and `ret_20d < -0.15` and `v6_ats_z > 4.0` |
| `SS2_S4` | `BULL` | `T1` | `B_LATENT` | `v6_sma20_dist < -0.05` and `v6_vwap_dist_atr < 1.0` and `v6_ats_z > 5.0` |
| `SS2_S5` | `BULL` | `T1` | `B_LATENT` | `v6_atr14 < 1.5` and `v6_sma20_dist < -0.10` and `v6_sma50_vs_200 < -0.15` |
| `SS2_S6` | `BULL` | `T2` | `B_LATENT` | `v6_rsi14 < 35.0` and `v6_sma20_dist > -0.08` and `v6_sma50_vs_200 < -0.20` |
| `SS2_S7` | `BULL` | `T2` | `B_LATENT` | `v6_rsi_accel > 0.0` and `v6_sma50_vs_200 < -0.30` and `v6_atr14 < 1.0` |
| `SS2_S8` | `BULL` | `T2` | `B_LATENT` | `v6_rsi_accel > 1.0` and `v6_rsi_slope > 0.0` and `v6_sma50_vs_200 < -0.30` |
| `SS2_S9` | `BULL` | `T2` | `B_LATENT` | `v6_rsi14 > 40.0` and `v6_sma50_dist < -0.10` and `v6_ats_pos_streak > 3.0` |
| `SS2_M1` | `BULL` | `T1` | `MID` | `ret_60d < -0.20` and `v6_ats_z_slope_4w < 0.0` and `v6_tstat_5 > 0.5` |
| `SS2_M2` | `BULL` | `T1` | `MID` | `v6_sma20_dist > -0.08` and `v6_ats_z_slope_4w < 0.0` and `v6_tstat_5 > 0.5` |
| `SS2_M3` | `BULL` | `T1` | `MID` | `v6_sma20_dist < -0.08` and `v6_ats_z_slope_4w > 0.0` and `v6_price_vs_52w_high < 0.40` |
| `SS2_M4` | `BULL` | `T2` | `MID` | `v6_rsi14 < 30.0` and `v6_sma20_dist < -0.12` and `v6_ats_pct_off_peak_12w > 0.70` |
| `SS2_M5` | `BULL` | `T2` | `MID` | `v6_rsi14 < 30.0` and `v6_sma200_slope_20d > 0.001` and `v6_ats_pct_off_peak_12w > 0.60` |
| `SS2_M6` | `BULL` | `T2` | `MID` | `v6_rsi14 < 32.0` and `v6_sma200_slope_20d > 0.002` and `v6_ats_ratio_to_8w < 0.60` |

### 4.3 v6.3 Short additions (used in `v6.3hybrid`)
| System | Scope | Tier | Lane | Conditions (AND) |
|---|---|---|---|---|
| `SN1` | `NEUTRAL` | `T1` | `B_LATENT` | `v6_rsi_accel > 3.0` and `v6_vwap_dist_atr < 1.0` and `v6_latent_score < 15.0`, plus `VIX_DN` required |
| `SN4` | `NEUTRAL` | `T2` | `B_LATENT` | `v6_rsi_slope < 0.0` and `v6_ats_pct_off_peak_12w > 0.50` and `v6_latent_score < 10.0` |

## 5) Short-to-Long Conversion
Pseudo-system:
1. `S2_SHORT_TO_LONG`
2. Triggered only when row is SHORT candidate and not already LONG.
3. Uses the same condition set as long `S2`.
4. Emits LONG direction with:
   - `v6_stop_loss_pct = 0.08`
   - `v6_wr_prior = 0.80`
   - `v6_version = 6.1`

## 6) Rule Application Semantics

### 6.1 Scope handling for long systems
1. `NEUTRAL` -> only `market_regime == NEUTRAL`
2. `BULL_STRICT` -> only `market_regime == BULL`
3. `BULL_LEGACY` / `BULL_PB` -> `BULL` or `PEAK_BULL`
4. `PB_ONLY` -> `is_peak_bull == 1`
5. `ANY_NON_BEAR` -> all except `BEAR`
6. `BEAR` -> only `BEAR`

### 6.2 v6.2 prefilters
Long v6.2 prefilter:
1. block if `v6_quality_score == 10`
2. block if `v6_ats_phase_label == SATURATED_HIGH`

Short v6.2 prefilter:
1. block if `v6_quality_score in {9,10}`
2. block if `v6_ats_phase_label == SATURATED_HIGH`

### 6.3 Long post-match policies
Applied after raw long-rule matches:
1. Remove pure `S10G` rows (`S10G` removed; if no other system remains => block)
2. If `NEUTRAL_VIX_DN`, keep only `{N1, S4}`
3. Apply N2 earnings veto: if `N2` matched and `0 <= v6_days_to_earnings <= 5` => block
4. BL earnings pruning:
   - `BL1` and `BL3`: require finite earnings horizon
   - `BL2`: allow `NA` or `[0,5]`; block other finite values

### 6.4 Short-specific policies
1. Global veto: block `T2 + BULL(non-peak) + B_LATENT` rows
2. `SN1` requires `VIX_DN` (`v6_vix_close < v6_vix_sma`)

## 7) Priority Assignment

### Long systems
1. Static long priorities are re-ranked globally by:
   - higher `wr_prior`
   - higher `max_win_5d`
   - less severe `max_loss_5d`
2. Then converted to ladder: `10, 20, 30, ...`

### Short systems
1. Static short priorities are the fixed values embedded in short rules (`210...370` range).

### Dynamic override
1. If `v6_dynamic_priority.json` contains system override, that value replaces static priority.
2. `v6_priority_source` is set to `dynamic_override` or `static`.

## 8) Current Production Suite (effective)
With `STEP5_V6_SHORT_SUITE=v6.3hybrid`:
1. Long side: all 36 long systems + post-match policies above
2. Short side: all v6.2 short systems + `SN1` + `SN4` + short-side veto/prefilters
3. Conversion side: `S2_SHORT_TO_LONG` enabled unless `--no-short-convert` is passed
