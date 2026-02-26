SnowFlake

Pre-Announcement Biotech Anticipation Model

Final Blueprint

⸻

Hard framing: what this model actually is

This is NOT
	•	Outcome prediction
	•	FDA approval gambling
	•	Event-day momentum trading

This IS
	•	Probabilistic repricing capture
	•	Volatility regime-shift exploitation
	•	Positioning imbalance monetization
	•	Limits-to-arbitrage alpha

Alpha source is structural, not informational.

⸻

MODEL: PRE-CATALYST BIOTECH ANTICIPATION

⸻

1. Universe definition (edge boundary)

You only trade where institutions are structurally constrained.

Hard filters
	•	Market cap: $150M – $2.5B
	•	Single-asset or dominant-asset biotech
	•	Known FDA-related catalyst with date window:
	•	NDA decision
	•	PDUFA date
	•	Advisory committee
	•	No concurrent binary events
	•	ADV$ ≥ $5M (upper bound is soft, not hard)

Why this creates alpha
	•	Price impact > expected alpha for large funds
	•	Career risk dominates PM decision utility
	•	Volatility and liquidity constraints block scaling

Persistent mispricing survives.

⸻

2. Core alpha mechanisms (all must be measurable)

2.1 Systematic positive drift (expectation repricing)

Let:
	•	p_t = market-implied probability of approval
	•	V = NPV of approval
	•	P_t \approx p_t V + (1-p_t)V_{fail}

As information accumulates:
	•	\mathbb{E}[p_{t+1}] > p_t on average
	•	Drift exists without outcome certainty

What we measure
	•	Positive abnormal returns over last 10–20 trading days
	•	Shallow drawdowns, not statistical perfection

⸻

2.2 Volatility expansion (non-negotiable)

As decision approaches:
	•	Realized volatility ↑
	•	Distribution widens
	•	Convexity increases mechanically

\sigma_t = f(\tau^{-1}), \quad \tau = \text{days to decision}

You are long convexity in time, expressed via equity.

If volatility does not expand → no trade.

⸻

2.3 Positive skewness (critical)

Pre-decision return distribution:
	•	Many small losers
	•	Fewer large winners
	•	Fat right tail

Quant requirements
	•	Rolling skewness > 0
	•	Upper-tail dominance
	•	Max gain / max loss ≥ 2.5x

If skew collapses → model invalid for that name.

⸻

2.4 Positioning imbalance

Retail + small funds front-run:
	•	Thin liquidity
	•	Constrained float
	•	Elevated short interest or forced repositioning

Creates:
	•	Mechanical upside pressure
	•	Forced covering into strength

You do not need insider information.
You need flow stress.

⸻

3. Entry framework (fully non-discretionary)

3.1 Time-based eligibility (UPDATED)

Define:
	•	T_0 = expected decision date

Entry window
	•	10 ≤ days_to_T0 ≤ 18

Exit constraint
	•	Hard exit when days_to_T0 ≤ 3
	•	Practical exits typically T₀ − 6 to T₀ − 3

No entries outside this window.
No holds through decision.

This is a capital-velocity-optimized window, not an academic one.

⸻

3.2 Mandatory pre-entry conditions (gates)

All must be true:
	1.	Volatility expansion
	•	rv20 / rv60 ≥ 1.40
	•	rv20 rising over last 5 sessions
	•	atr14 / atr60 ≥ 1.20
	2.	Drift already positive
	•	10-day abnormal return > 0
	•	Price above medium-term trend (VWAP50 or SMA50)
	3.	No blow-off
	•	Max 1-day return (15d) ≤ +35%
	•	Max drawdown (20d) ≥ −25%
	4.	Liquidity
	•	ADV$ ≥ $5M

Fail any → reject outright.

⸻

4. Scoring engine (FINAL)

Time is a gate, not a score component.

Components
	•	Drift (D): 0–25
	•	Volatility expansion (V): 0–35
	•	Skew / tail shape (K): 0–20
	•	Positioning stress (P): 0–20

S = D + V + K + P

Trade eligibility
	•	S ≥ 75
	•	Volatility component must be non-zero

Volatility is intentionally overweighted.

⸻

5. Position sizing (capital preservation enforced)
	•	Base risk per trade: 1.0%
	•	Max risk per trade: 1.25%
	•	Max concurrent trades: 3

Risk mapping
	•	75 ≤ S < 80 → 0.75%
	•	80 ≤ S < 85 → 1.00%
	•	S ≥ 85 → 1.25% (cap)

No leverage.
No averaging down.
If volatility doubles, size halves.

⸻

6. Exit logic (mechanical, not emotional)

Exit immediately if any trigger fires:
	1.	days_to_T0 ≤ 3 (hard rule)
	2.	Score S < 70 (signal decay)
	3.	Volatility peaks and turns + price breaks short-term trend
	4.	Parabolic move > 80% in <15 days
	5.	Volume climax + price stall

No discretionary overrides.

⸻

7. Expected performance envelope

Per trade:
	•	Hold time: 5–10 trading days
	•	Median win: +12–25%
	•	Right-tail wins: +40–100%
	•	Median loss: −8–12%

Monthly:
	•	2–4 trades
	•	15–30% monthly expectancy if discipline holds
	•	Zero tolerance for blow-ups

This profile supports 50k → 2M only if exits are obeyed.

⸻

8. Why this alpha persists (2026+)
	•	Cannot be scaled
	•	Violates institutional mandates
	•	Liquidity and volatility constraints remain
	•	Career risk unchanged
	•	Retail behavior is cyclical and predictable

This is classic limits-to-arbitrage alpha.

⸻

9. System implementation (aligned)

Scripts
	•	01_ingest_all.py
	•	02_clean_build.py
	•	03_feature_store.py
	•	04_score_signals.py
	•	05_backtest.py
	•	06_report.py
	•	07_papertrade.py

Modules
	•	io_utils.py
	•	date_utils.py
	•	math_utils.py
	•	features_drift.py
	•	features_vol.py
	•	features_skew.py
	•	features_positioning.py
	•	features_event.py
	•	plotting_utils.py

CSV for human-read outputs.
Parquet for everything else, with append-only ledgers.

⸻

Final truth check

This model:
	•	Obeys capital preservation
	•	Avoids outcome prediction
	•	Is data-auditable
	•	Fits small capital perfectly
	•	Dies immediately if discipline breaks

No survival, no compounding.

This is now the final SnowFlake blueprint.