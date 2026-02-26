
⸻

1. Should we collect gamma every 5 minutes?

No. You’re correct.

Gamma (GEX) does not change intraday.
It only changes when:
	•	option open interest updates
	•	options trade and settle overnight
	•	market makers hedge at scale
	•	OCC publishes the new OI file (one update per day)

Conclusion:
You only need one gamma snapshot per morning.
No intraday gamma updates needed.

⸻

2. Should Step 99 run every 5 minutes or 15 minutes?

Correct logic:

Gamma: once daily

Price action: every 15 minutes

Check direction: every 15 minutes

Check breakout attempt: every 15 minutes

Check whether price moving toward or away from gamma magnet: every 15 minutes

Running every 5 minutes adds no benefit and increases noise.
Running every 30 minutes creates latency and weak signals.

Best choice: 15 minutes

⸻

3. Should the rolling universe be last 10 days of Step 5 signals?

Yes.
This is the correct window.

Why 10 days:
	•	signals that faded often re-trigger after 3 to 6 days
	•	volatility consolidates
	•	price moves between gamma walls first
	•	you often miss the second breakout
	•	keeping 10 days allows catching revival signals

Rolling universe = all Step 5 signals from last 10 days.

This should be a single parquet file:

/data/signals/step5b_enriched_history.parquet

Step 99 reads the last 10 days from this.

⸻

4. Should short float be included?

Here is the facts-only rule:

Short float HIGH (above 15 percent):
	•	Breakouts are more violent
	•	Failures become deep dips first
	•	Direction is unstable
	•	Noise increases
	•	Stops are frequently taken out
	•	You need wider buffer
	•	Entries must be tighter

Short float LOW (below 5 percent):
	•	Smoother trends
	•	Breakouts more reliable
	•	Lower chance of fake dips
	•	Better for swing and structured breakouts

Your model’s issue:

Breakouts with high short float often dip before the real move.
You get stopped out early.
That’s exactly consistent with your observations.

Should we filter on short float?

Not filter.
We should create a “high short float adjustment”:

If short_float_pct_float > 10 percent:
	•	require stronger premarket trend
	•	require breakout into gamma empty space
	•	use wider ATR buffer
	•	ignore signals where gamma magnet is far above price
	•	skip signals where price is pinned between two gamma magnets

So yes, we include short float, but as a modifier, not a blocker.

⸻

5. Now the main blueprint: Step 99 (Live Direction Validator)

Here is the structure.

⸻

STEP 99: LIVE SIGNAL VALIDATOR

Purpose:
Fix the one real flaw in the model:
signals look good at 4 PM, but by 9:30 AM the next day they have reversed or faked out.

Step 99 decides:
	•	TRADE NOW
	•	WAIT
	•	SKIP

And only TRADE NOW names go into Step 7.

⸻

5.1 Inputs

From daily batch:
	•	last 10 days of Step 5 signals
	•	enriched indicators (vwap drift, slope, absorption, compression)
	•	float, short float, insider & institutional ownership

From morning (daily):
	•	one gamma snapshot for each ticker
(we compute gamma bands from open interest)

From intraday (every 15 minutes):
	•	5m OHLCV
	•	premarket high/low
	•	live volume
	•	live volatility (ATR 5m)
	•	VWAP deviation intraday
	•	relative position inside gamma walls

⸻

5.2 What Step 99 checks

Check 1: Gamma alignment
	•	If price is moving toward the main GEX magnet → positive
	•	If price is moving away → negative
	•	If price is pinned in gamma sandwich → skip

Check 2: First 15 minutes trend
	•	measure whether opening drive aligns with breakout direction
	•	if direction mismatch → do not enter yet
	•	if match → high probability signal

Check 3: Range positioning

Price relative to:
	•	yesterday’s AVWAP
	•	today’s VWAP
	•	gamma lower rail
	•	gamma upper rail
	•	previous swing high/low

Check 4: Noise filter for high short float

If short_float > 10 percent:
	•	require price to reclaim VWAP
	•	require volume ramp
	•	require clean direction
	•	no entry if chop

Check 5: Fail-then-bounce pattern

If price dips toward gamma support:
	•	wait until bounce
	•	do not enter during the dip
	•	enter after reclaiming VWAP

Check 6: Proximity to breakout zone

Simple rule:
	•	price must be within 0.5 ATR of breakout level
	•	otherwise skip until it gets close

⸻

5.3 Step 99 outputs

TRADE NOW

if:
	•	price moves toward gamma target
	•	VWAP reclaimed
	•	first 15m trend matches direction
	•	breakout zone approached
	•	no gamma wall directly above

WAIT

if:
	•	price is heading toward gamma support
	•	or price is mid-range
	•	or first 15m direction is opposite
	•	or high short float dip

SKIP

if:
	•	price pinned between gamma walls
	•	premarket breaks structure
	•	low volume
	•	ATR spike risking noise
	•	direction completely reversed

⸻

5.4 Step 99 structure (file)

scripts/step99_live_validator.py


⸻

5.5 Execution schedule

Pre-market, once
	•	fetch gamma
	•	fetch yesterday Step 5 signals
	•	build “candidate list”

Market open: every 15 minutes
	•	fetch OHLCV 5m for each name
	•	evaluate conditions
	•	produce TRADE / WAIT / SKIP decisions
	•	write to a small CSV:

/data/live/step99_live_decisions.csv

If TRADE:

Push row into Step 7 and generate final plan.

If WAIT:

Hold until next cycle.

If SKIP:

Remove it entirely.

⸻