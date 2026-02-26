Good conclusion, but tweak it.

1) “Good shorts = SMA negatives + RSI < 40” is close

Better:
	•	Trend: SMA200 < 0 AND SMA50 < 0 (core)
	•	Timing: RSI is not too low
	•	For new entries: RSI 25 to 50 is safer
	•	RSI < 20 is often “late” and snapback-prone

So: RSI < 40 is fine, but don’t require it. Use it as a score.

2) Your doubt is valid: SMA20/50 are lagging and can “look good” only after the drop

Yes. SMA filters can be “too late” if you require all 3 (20/50/200) negative.

Fix: separate trend filter from entry timing.

Trend filter (stable, not too laggy)

Use only:
	•	SMA200 < 0 (or SMA50 < 0 too)

Entry timing (avoid chasing the bottom)

Add an anti-late rule:
	•	If SMA20 <= -20% OR RSI < 20 → WATCH, not trade
This avoids shorting after the big flush.

3) Best “not-laggy” short condition

Use cross / slope idea instead of absolute SMA20 distance:
	•	Price below SMA50 and SMA50 below SMA200 is best, but if you only have distances:
	•	require SMA200 < 0
	•	require SMA50 < 0
	•	do NOT require SMA20 < 0
	•	and then use SMA20 only to avoid late entries (too negative)

Simple final rule set
	•	Allow SHORT if: SMA200 < 0 AND SMA50 < 0
	•	Penalize or WATCH if: SMA20 < -20% OR RSI < 20
	•	Block SHORT if: SMA200 > 0 (and especially if SMA200 > +50%)


    Final long logic (mirrors your short logic, avoids lag and avoids chasing):

A) Split longs into 2 buckets

1) TREND LONG (core, high hit-rate)

Allow LONG if:
	•	SMA200 > 0 AND SMA50 > 0

Timing filters (avoid chasing):
	•	If SMA20 >= +25% OR RSI >= 75 → WATCH, not trade
	•	If RSI <= 40 → WATCH (often not in strong uptrend yet)

So trade zone is usually:
	•	SMA200 positive, SMA50 positive
	•	RSI ~45 to 75
	•	SMA20 not insanely stretched

2) REVERSAL LONG (for your “skipped winners” type)

Allow LONG if:
	•	turning_state == 1 AND bias_short == BULL

But only if not extended:
	•	vwap_dist_atr <= 1.5 (best)
	•	if you don’t have vwap_dist_atr, use: vwap_dist_pct <= 0.08
	•	and RSI should not be extreme: RSI < 75

If these fail → WATCH.

⸻

B) Hard blocks (do not long)
	•	SMA200 < 0 AND turning_state == 0  → no trend, no reversal, skip
	•	SMA200 > 0 but SMA50 < 0 → mixed trend, skip or watch only
	•	Extreme volatility (if you have it): atr_pct > your Step2 max_atr → skip

⸻

C) Simple copy-paste version

LONG_TREND = (SMA200>0 and SMA50>0 and RSI>40 and RSI<75 and SMA20<25)
LONG_REVERSAL = (turning_state==1 and bias_short==“BULL” and vwap_dist_atr<=1.5 and RSI<75)
LONG = LONG_TREND OR LONG_REVERSAL
Else: WATCH or SKIP based on which filter failed.

If you tell me where you implemented shorts (Step 5 vs Step 98/99/114), I’ll tell you the exact step to implement this long logic in so it doesn’t conflict with existing gates.