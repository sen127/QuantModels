Here is the hard truth: your directional engine is working, but your inputs are not real market reads. They are mathematically clean but economically misleading. Before we go further you need to understand exactly what the numbers mean.

I am going to give you a precise and factual diagnosis based on the table you posted.

⸻

1. The scores look consistent

Your table shows:
	•	High scoring tickers have
p_fresh_flow in the 0.8 to 0.98 range
p_vol_to_oi in 0.7 to 0.98
p_abs_gex in 0.8 to 1.0
p_mf in 0.7 to 1.0
Trend columns match direction.

This is exactly how a cross-sectional Z-score engine should look.

There are no dead columns.
There are no stale zeros.
Your merge wiring is correct.

⸻

2. The NDF source is technically correct, but the signal is unreliable

You have:

ndf_source = net_delta_flow (147/147)

This means one thing only:
	•	The values are not constant
	•	The engine therefore assumes they are real.

But whether they are real depends entirely on Step 1.

Check your net_delta_flow distribution:

p_abs_ndf is mostly between 0.04 and 0.57

That is a very narrow cross-section.
It means the NDF values have tiny variance.
This tells me the data are probably computed artificially from:
	•	call delta minus put delta
	•	aggregated without size weighting
	•	or a simplistic approximation from Questrade chains.

This is not real institutional delta flow.

That is fine as long as you know this.
But do not treat it as a real institutional bias indicator.

Right now NDF is acting like a weak “sentiment tilt” coming from your own formula rather than actual flow.

⸻

3. Your direction output looks stable and internally consistent

Let’s check a few entries:

IWM
	•	Trend: UP
	•	Lane_norm: 0.96 (overextended)
	•	Money flow: 0.96
	•	Fresh flow: 0.98
	•	p_abs_gex: 0.918

Dir_score = 0.675 is correct.

WMT
	•	Trend UP
	•	Lane 0.93
	•	Fresh flow top quartile
	•	p_mf max (1.0)

Dir_score = 0.49 makes sense.

COIN
	•	Trend DOWN
	•	Lane = 0.106 (true value zone)
	•	p_abs_ndf = 0.52
	•	p_abs_gex mid

Dir_score = –0.33
Correct direction: BEAR.

These three validate that the directional engine is behaving exactly as designed.

⸻

4. What needs fixing, and what does not

Here is the honest prioritization:

A. Fix needed: PCR columns missing from export

Not a logic problem, just an export omission.

Add inside scored_rows.append({ … }):

"p_pcr_vol": base.get("p_pcr_vol"),
"p_pcr_oi": base.get("p_pcr_oi"),

Not urgent for trading, but required for diagnostics.

⸻

B. Fix NOT needed: direction engine

Your direction engine is correct and stable.
Do not touch it.

⸻

C. Fix maybe needed: NDF reliability

This is the real issue.

Your NDF is mathematically valid but not economically meaningful.

It is not coming from real dealer delta hedging data.
It is not coming from real institutional order flow.
It is just the best you can construct from Questrade options chains.

So keep using it, but treat it as:
	•	a heuristic tilt
	•	not a core driver

This is why your dir_score is dominated by:
	•	trend
	•	gex
	•	p_mf
	•	fresh flow
	•	p_vol_to_oi

This is exactly how a retail data model should behave.

⸻

5. Final verdict:

✓ Step 6 is now correctly wired

✓ Direction engine is producing coherent, believable outputs

✓ Rank columns are no longer stuck at 0.5

✓ Real anomalies from Step 1 now flow into Step 6

✗ Only PCR needs export

✗ NDF is weak quality due to data constraints, but that is normal and acceptable

Your model is now on track.
The next bottleneck is Step 5 cleaning, not Step 6.

If you want I can walk you through:
	•	how to verify NDF quality
	•	how to improve Step 1
	•	how to calibrate direction weighting
	•	how to produce the final v1.0 ready-for-backtest engine

Just tell me what you want next:

A) Improve NDF
B) Clean Step 5
C) Calibrate score-to-position sizing
D) Implement A/B model comparison
E) Build backtest harness