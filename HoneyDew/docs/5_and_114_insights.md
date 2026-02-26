Below is the **exact logic and formulas** from the code, broken into **Step5** and **Step114** so you can compare apples‑to‑apples. I’ll keep it precise and reference the exact file locations.

**Step5 (entry direction logic)**  
File: `/Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/scripts/step5_entry_trigger.py`

**A) BREAKOUT regime (direction = LONG/SHORT/BOTH/SKIP)**  
Core logic is in `/Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/scripts/step5_entry_trigger.py:900` through `/Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/scripts/step5_entry_trigger.py:1119`.

1. **Consolidation range**
- `range_high = max(high)`  
- `range_low = min(low)`

2. **Trigger buffer**
- `eff_buffer = buffer_pct`
- If `buffer_atr_mult > 0` and `atr_pct` is valid:
  - `eff_buffer = max(eff_buffer, atr_pct * buffer_atr_mult)`
  - `buffer_source = "ATR"` if ATR is dominant
- `eff_buffer = min(eff_buffer, buffer_cap_pct)`

3. **Triggers**
- `long_trigger = range_high * (1 + eff_buffer)`
- `short_trigger = range_low * (1 - eff_buffer)`

4. **Range width hard gate**
- `range_pct = (range_high - range_low) / last_close`
- If `range_pct > breakout_range_max_pct` → **SKIP**

5. **Volume expansion**
- `vol_ma = mean(volume over pre-window)`
- `vol_expansion = last_vol >= vol_ma * vol_mult`

6. **Anchored VWAP**
- `avwap` anchored from consolidation start  
- `vwap_dist_pct = (last_close - avwap) / avwap`
- `vwap_pinned = abs(last_close - avwap) / last_close < vwap_pin_pct`
- `vwap_unpinned = not vwap_pinned`

7. **Acceptance window**
- `accept_long = all(last_k_closes >= long_trigger)`  
- `accept_short = all(last_k_closes <= short_trigger)`
- If `vwap_dist_pct < -VWAP_ACCEPT_TOL_PCT` → `accept_long = False`  
- If `vwap_dist_pct > +VWAP_ACCEPT_TOL_PCT` → `accept_short = False`

8. **VWAP trend filter**
- Uses `vwap_drift_atr` and `avwap_slope_(atr|norm)`  
- `accept_vwap_trend_long = drift_ok_long AND slope_ok_long`  
- `accept_vwap_trend_short = drift_ok_short AND slope_ok_short`

9. **Deal‑pop fade kill switch**
- `deal_pop_fade = deal_pop_fade_flag(...)`

10. **Final direction**
- `long_ok = not deal_pop_fade AND accept_long AND vol_expansion AND vwap_unpinned AND (not broke_up OR accept_vwap_trend_long)`
- `short_ok = not deal_pop_fade AND accept_short AND vol_expansion AND vwap_unpinned AND (not broke_dn OR accept_vwap_trend_short)`

Direction:
- LONG if only `long_ok`
- SHORT if only `short_ok`
- BOTH if both
- SKIP otherwise

**B) LATENT regime (direction = LONG/SHORT/SKIP)**  
Core logic is in `/Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/scripts/step5_entry_trigger.py:1280` through `/Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/scripts/step5_entry_trigger.py:1362`.

1. **Quality gates**
- Must have `vwap_dist_pct`, `compression_score`, `vol_persist_60d`
- `compression_score >= latent_compression_min`
- `vol_persist_60d >= latent_volpersist_min`
- If `latent_absorption_min > 0`:
  - `absorption_count >= latent_absorption_min`

2. **Direction**
- `minv = latent_vwap_min`
- If `vwap_dist_pct >= minv` AND bias in `["", "BULL"]` AND `accept_vwap_trend_long` → LONG  
- If `vwap_dist_pct <= -minv` AND bias in `["", "BEAR"]` AND `accept_vwap_trend_short` → SHORT  
- Else SKIP

3. **LATENT triggers (for reference)**
- `bump = latent_trigger_bps / 10000`
- `long_trigger = last_close * (1 + bump)`
- `short_trigger = last_close * (1 - bump)`

---

**Step114 (intraday side scoring & selection)**  
File: `/Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/scripts/step114_dual_sniper_engine.py`

**A) Rolling window (ticker inclusion)**
- Filters by `signal_date` age within `rolling_ticker_window_bdays`  
  `/Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/scripts/step114_dual_sniper_engine.py:317` and `/Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/scripts/step114_dual_sniper_engine.py:1229`.

**B) Side scoring matrix (LONG & SHORT computed separately)**  
Core logic in `/Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/scripts/step114_dual_sniper_engine.py:540` through `/Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/scripts/step114_dual_sniper_engine.py:648`.

1. **GEX scale**
- `gamma_strength` clipped [0,1]
- `abs_net_rank = rank(|net_gex|)`
- `abs_gross_rank = rank(|gross_gex|)`
- `net_per_mcap = |net_gex| / market_cap`
- `net_per_mcap_rank = rank(net_per_mcap)`
- `gex_scale = mean(gamma_strength, abs_net_rank, abs_gross_rank, net_per_mcap_rank)`

2. **Directional GEX component**
- `bias_sign = +1` if gamma_bias ∈ {UP, BULL, POS, LONG}  
- `bias_sign = -1` if gamma_bias ∈ {DOWN, BEAR, NEG, SHORT}
- `directional_long = 0.5 + 0.5 * bias_sign * gamma_strength`
- `directional_short = 0.5 - 0.5 * bias_sign * gamma_strength`
- `gex_long = 0.60 * gex_scale + 0.40 * directional_long`
- `gex_short = 0.60 * gex_scale + 0.40 * directional_short`

3. **Flow component**
- `flow_raw = flow_z_ticker` (fallback `flow_z`)
- `flow_long = sigmoid(flow_raw)`
- `flow_short = sigmoid(-flow_raw)`

4. **Trend component**
- `trend_long = sigmoid(trend_slope_z)`  
- `trend_short = sigmoid(-trend_slope_z)`
- Adjusted by `trend_state`:
  - If `trend_state == UP`: long *1.10, short *0.85  
  - If `trend_state == DOWN`: short *1.10, long *0.85

5. **Clearance component**
- `up_clear = dist_to_call_wall_atr / clearance_ref_atr`
- `down_clear = dist_to_put_wall_atr / clearance_ref_atr`

6. **Gravity component**
- `pressure_eff_z` → `p_long = sigmoid(pressure_eff_z)`; `p_short = sigmoid(-pressure_eff_z)`
- `w_component = clip(W_atr / gravity_watr_ref)`
- `align_flag`: 1 favors LONG, 0 favors SHORT, else neutral
- `gravity_long = 0.50*p_long + 0.30*w_component + 0.20*align_long`
- `gravity_short = 0.50*p_short + 0.30*w_component + 0.20*align_short`

7. **Side score formulas**
- **LONG score**  
  `side_score = 0.25*gex + 0.18*flow + 0.20*trend + 0.22*clearance + 0.15*gravity`
- **SHORT score**  
  `side_score = 0.35*gex + 0.25*flow + 0.10*trend + 0.20*clearance + 0.10*gravity`

**C) Gates (must pass)**  
From `/Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/scripts/step114_dual_sniper_engine.py:652` onward:
- gamma_core_valid == 1  
- spread <= max_spread_pct  
- not pin_risk  
- not dist_flag  
- clearance >= min_clearance_atr / clearance_ref_atr  
- channel_width_pct <= max_channel_width_pct  
- gex_component >= min_gex_component  
- gate_score >= gate_score_floor  
- sniper timing: vwap alignment + wall proximity + trend_z condition

**D) Threshold**
- `side_score >= enter_threshold`  
  - LONG uses `long_enter_threshold`
  - SHORT uses `short_enter_threshold`

---

**Quick comparison summary**
- **Step5**: price/volume/VWAP structure + regime‑aware, daily signal.  
- **Step114**: intraday options/gamma/flow + technical gates, dual‑side scoring.

If you want, I can build a **side‑by‑side table** or **a quick scoring simulator** (given a sample ticker snapshot) to compare the two on the same asset.