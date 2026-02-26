Here is the final SnowFlake scoring engine, consistent with the short-duration, high-conviction version and your “certainty per unit time” constraint. This is implementable directly in modules/ + 04_score_signals.py.

⸻

A. Hard gates (pass/fail)

If any gate fails: reject, score not computed.

Gate 0: Event validity
	•	T0_date exists and is within ±3 trading days confidence window
	•	days_to_T0 computed on trading calendar

Gate 1: Time window
	•	Entry allowed only if:
10 ≤ days_to_T0 ≤ 18
	•	If days_to_T0 < 10: reject
	•	If days_to_T0 > 18: reject (capital efficiency)

Gate 2: Volatility expansion must be real

All must be true:
	•	rv20 / rv60 ≥ 1.40
	•	rv20_slope_5d > 0 (rv20 increasing over last 5 sessions)
	•	atr14 / atr60 ≥ 1.20

Gate 3: Drift must already be positive

All must be true:
	•	abret_10d > 0 (abnormal return vs index proxy)
	•	close > vwap_50 (or close > sma50 if VWAP not available)

Gate 4: No blow-off / no broken tape

All must be true:
	•	max_1d_return_15d ≤ +35%
	•	max_drawdown_20d ≥ −25% (not in collapse)
	•	gap_risk_flag = 0 (if you track gaps; optional)

Gate 5: Liquidity minimum
	•	adv_dollar_20 ≥ $5,000,000

⸻

B. Scoring (0 to 100)

Compute only after gates pass.

Weighting
	•	Drift (D): 0–25
	•	Vol expansion (V): 0–35
	•	Skew / tail (K): 0–20
	•	Positioning stress (P): 0–20

Total:
S = D + V + K + P
Minimum to trade: S ≥ 75

Vol is overweighted by design.

⸻

C. Drift score D (0–25)

Inputs:
	•	abret_10d
	•	abret_20d
	•	trend_quality = 1 − (|max_dd_10d| / |abret_10d|) clipped to [0,1]

Scoring:
	•	Base drift points from abret_10d:
	•	if abret_10d ≥ 12%: 15
	•	8–12%: 12
	•	4–8%: 8
	•	0–4%: 4
	•	else: 0 (but gate already blocks)
	•	Add confirmation from abret_20d:
	•	if abret_20d ≥ 10%: +5
	•	5–10%: +3
	•	else: +0
	•	Add trend quality:
	•	+5 * trend_quality

Cap at 25.

Interpretation: we want run-up already happening with shallow pullbacks.

⸻

D. Volatility expansion score V (0–35)

Inputs:
	•	rv_ratio = rv20/rv60
	•	rv_accel = slope(rv20 over last 5 days) sign only
	•	atr_ratio = atr14/atr60
	•	optional: iv_20d_change if available

Scoring:
	•	rv_ratio points (0–20):
	•	≥1.80: 20
	•	1.60–1.80: 16
	•	1.40–1.60: 12
	•	else: 0 (gate blocks)
	•	rv_accel points (0–5):
	•	if rv_accel > 0: 5 else 0
	•	atr_ratio points (0–10):
	•	≥1.50: 10
	•	1.30–1.50: 7
	•	1.20–1.30: 4
	•	else: 0 (gate blocks)
	•	optional IV points (0–5):
	•	iv up meaningfully: +5
	•	flat: +0

Cap at 35.

Interpretation: vol must be high and still rising.

⸻

E. Skew / tail score K (0–20)

Inputs:
	•	skew_20d (rolling skewness)
	•	tail_ratio = max_up_15d / abs(max_down_15d)
	•	right_tail_share = sum(top3_up_days) / abs(sum(top3_down_days))

Scoring:
	•	skew points (0–8):
	•	skew ≥ 0.75: 8
	•	0.40–0.75: 6
	•	0.10–0.40: 3
	•	else: 0
	•	tail_ratio points (0–8):
	•	≥2.5: 8
	•	1.8–2.5: 6
	•	1.2–1.8: 3
	•	else: 0
	•	right_tail_share points (0–4):
	•	≥1.5: 4
	•	1.1–1.5: 2
	•	else: 0

Cap at 20.

Interpretation: we require visible positive skew before entry.

⸻

F. Positioning stress score P (0–20)

Two tiers depending on data availability.

If you have float + short interest

Inputs:
	•	float_mcap_ratio = float_usd / mcap
	•	short_float = short_interest / float_shares
	•	volume_surge = vol_5d / vol_20d

Scoring:
	•	float tightness (0–8):
	•	float_mcap_ratio ≤ 0.35: 8
	•	0.35–0.55: 5
	•	else: 2
	•	short pressure (0–7):
	•	short_float ≥ 0.15: 7
	•	0.08–0.15: 4
	•	else: 1
	•	volume surge (0–5):
	•	≥1.8: 5
	•	1.3–1.8: 3
	•	else: 1

Cap at 20.

If you do NOT have float/short data (MVP proxy)

Use:
	•	volume_surge = vol_5d / vol_20d
	•	range_expansion = atr14/atr60
	•	failed_breakdown_flag (price reclaimed sma20 after breaking below; optional)

Scoring:
	•	volume_surge (0–10):
	•	≥2.0: 10
	•	1.5–2.0: 7
	•	1.2–1.5: 4
	•	else: 1
	•	range_expansion (0–7):
	•	≥1.5: 7
	•	1.3–1.5: 5
	•	1.2–1.3: 3
	•	else: 0
	•	reclaim / failed breakdown (0–3):
	•	flag=1: 3 else 0

Cap at 20.

Interpretation: we measure “crowding pressure” even if we lack perfect data.

⸻

G. Trade eligibility

A ticker-day becomes a candidate if:
	•	passes all gates
	•	S ≥ 75

⸻

H. Position sizing mapping (simple and safe)

Base risk per trade: 1.0%
Max risk per trade: 1.25%
Risk used:
	•	if 75 ≤ S < 80: 0.75% risk
	•	80–85: 1.00% risk
	•	85+: 1.25% risk (cap)

Max concurrent trades: 3

⸻

I. Exit rules (mechanical)

You exit when any triggers:
	•	days_to_T0 ≤ 3 (hard exit)
	•	Score drops below 70 (score decay)
	•	rv20_slope_5d < 0 AND close < sma20 (vol peak + breakdown)
	•	stop-loss based on risk model (you can start with −12% hard stop)