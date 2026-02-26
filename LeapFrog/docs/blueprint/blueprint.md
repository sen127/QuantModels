Below is a copy paste blueprint you can drop into a new chat. It is detailed, concrete, and written like an implementation spec.

⸻

FORCED FLOW EVENT CONTINUATION BLUEPRINT v1.0

Goal
Build a retail-viable, institutional-style equity strategy that exploits mandatory mechanical flows.

Target
Account size: 50k
Commission: high (10 per trade)
Therefore: low frequency, multi percent moves per trade, 2 to 10 day holds
No intraday HFT, no L2 required

Core idea
Trade only events that create forced buying or selling by institutions, indexers, or underwriters, and hold through the multi day flow period.

Return objective
Per trade target: 3 to 12 percent move
Holding period: 2 to 10 trading days
Hit rate target: 55 to 70 percent depending on event type and filters

Universe filters
Use liquid enough to reduce slippage but not so large that flows have no impact.

Hard filters
• Price: 5 to 200
• ADV 20d: > 5M USD
• Spread: < 20 bps (use proxy: not penny stock, avoid illiquid small caps)
• Exclude biotech binary names by default unless event is index inclusion or forced flow is clearly defined
• Exclude stocks within earnings window: days_to_earnings in [-1, +2] skip, in [3, 7] size down

Data sources retail accessible
	1.	SEC EDGAR filings
• 8-K, 424B, S-3, S-1, prospectus supplements, tender offer docs
	2.	Press releases (issuer IR pages, PR wires)
	3.	Index provider announcements
• S&P index announcements, Nasdaq listing notices
	4.	Russell and MSCI membership lists
• quarterly membership updates
	5.	ETF rebalance and holdings
• iShares, Vanguard, SPDR publish holdings, methodology, rebalance schedules
	6.	Price and volume
• daily OHLCV from Tiingo, Polygon, Yahoo, FactSet if available

System architecture
Build 5 modules:

Module A: Event ingestion
A1. Daily pull list of new events
A2. Parse event metadata into a normalized event table

Normalized event table schema
• ticker
• event_type
• event_time_utc or event_date
• announce_date
• effective_date (if applicable)
• event_direction: BUY_FLOW or SELL_FLOW or MIXED
• event_strength_score 0 to 100
• expected_flow_window_bdays: integer
• source_url or filing_id
• confidence: HIGH, MED, LOW

Module B: Event classifier rules
Implement event types with explicit triggers.

Event types and mechanical edge logic
	1.	Index inclusion or deletion
event_type: INDEX_ADD or INDEX_DROP
Direction
• add: BUY_FLOW
• drop: SELL_FLOW
Flow window
• announcement day through effective close, plus 1 to 3 days after
Strength score inputs
• index importance (S&P 500 > S&P MidCap > small index)
• estimated index AUM tracking
• stock ADV vs estimated flow
Key filter
• flow_to_adv = estimated_flow_usd / adv_usd
Trade only if flow_to_adv > 0.3 and < 4.0
Too small = no impact, too big = chaos
	2.	Secondary offering priced
event_type: FOLLOW_ON or ATM_PRICED
Direction
• typically SELL_FLOW short term due to dilution and distribution
But can flip to BUY_FLOW if priced well and market absorbs
Flow window
• pricing date + 1 to 5 days
Strength inputs
• offering_size_pct = offering_usd / market_cap
• discount_to_prev_close
• underwriter tier
Trade logic choices
• default: short weak deals, long strong absorption deals
Absorption rule
• if day1 volume > 2x 20d and close in top 40 percent of day range and next day holds VWAP, treat as absorption and go long continuation
• else short bounce failures
	3.	Accelerated share repurchase or buyback acceleration
event_type: ASR or BUYBACK_ACCEL
Direction: BUY_FLOW
Flow window
• 3 to 15 days depending on size and structure
Strength inputs
• authorization_pct = buyback_usd / market_cap
• ASR explicitly stated = very strong
Filter
• avoid if blackout imminent, or if buyback is only authorization with no near term execution detail
	4.	Tender offers and Dutch auctions
event_type: TENDER
Direction
• if tender price above market: BUY_FLOW anchor
Flow window
• until expiration, often mean reversion to tender price
Key metrics
• spread_to_tender = (tender_price - price) / price
Retail constraints
• execution risk and corporate action complexity
Rules
• only trade if spread_to_tender between 2 percent and 12 percent and liquidity adequate
• exit before expiration minus 2 days
	5.	Merger spreads and deal updates
event_type: MNA
Direction
• target: BUY_FLOW toward deal price
• acquirer: often SELL_FLOW short term
Rules
• only cash deals or highly confident stock deals
• need probability estimate, or use simple filters
Retail version
• trade only when spread widens due to noise and then contracts
Data needed
• deal price, expected close date, regulatory risk flags
	6.	Credit rating upgrade or downgrade
event_type: CREDIT_UP or CREDIT_DOWN
Direction
• upgrade: BUY_FLOW
• downgrade: SELL_FLOW
Flow window
• 2 to 7 days
Why it works
• mandates force holdings changes in credit constrained funds
Filters
• only for companies with meaningful debt and in rate sensitive sectors
• confirm with volume spike day0 or day1
	7.	ETF rebalance and forced quarterly flow
event_type: ETF_REBAL
Direction
• depends on weight change direction
Data approximation
• use holdings changes at rebalance date
Flow window
• rebalance date minus 2 to plus 2 days
Retail implementation
• focus on known big rebalances: Russell, MSCI quarterly, sector ETFs

Module C: Signal generation
Convert event into a trade candidate with entry, stop, target, and time stop.

Signal schema
• ticker
• side LONG or SHORT
• signal_date
• event_type
• expected_hold_bdays
• entry_model: PULLBACK_VWAP or BREAK_DAY1_HIGH or CLOSE_CONFIRM
• entry_level
• stop_level
• target_1, target_2
• time_stop_bdays
• size_mult (risk multiplier)

Entry models
Use 3 entry templates, no chart guessing.

Template 1: Day +1 pullback to VWAP continuation
Best for: index add, buyback accel, post offering absorption
Rules
• require event day volume > 1.8x 20d
• day +1: enter on pullback to anchored VWAP from event day
• if never pulls back: enter on break of day +1 first hour high

Template 2: Break and hold of event day high or low
Best for: clean directional forced flow
Rules
• long if breaks event day high and closes above it, enter next day with stop below event day midpoint
• short symmetric

Template 3: Mean reversion to known anchor price
Best for: tender offers, deal spreads
Rules
• enter when spread widens beyond threshold then stabilizes
• target partial at mid spread compression, full at tender or deal implied price

Stops and exits
Stop rules must reflect event structure, not ATR only.

Stop rules
• For LONG continuation: stop below event day low or below AVWAP minus buffer
• For SHORT after offering: stop above event day high plus buffer
Buffer
• max(0.5 * ATR, 0.3 percent of price)

Exit rules
• partial at 1R
• remainder trail by 2 day low for longs, 2 day high for shorts
• hard time stop at expected_hold_bdays

Module D: Risk and allocation
Because commissions are high, do fewer trades with larger expected move.

Constraints
• max concurrent trades: 3 to 6
• risk per trade: 0.5 to 1.0 percent of equity
• if multiple trades same sector: cap sector risk to 1.5 percent

Risk multipliers
• HIGH confidence event: 1.0
• MED confidence: 0.7
• LOW: 0.4 or skip

Earnings risk overlay
Compute days_to_earnings
• abs(days_to_earnings) <= 1 skip
• days_to_earnings in [2, 5] size_mult *= 0.6
• days_to_earnings in [6, 10] size_mult *= 0.85

Module E: Backtest and evaluation
You need to know if this works before scaling.

Backtest approach
Event based backtest, not daily scan backtest.

Minimum evaluation metrics
• win rate
• average winner percent
• average loser percent
• expectancy per trade
• average hold days
• max adverse excursion
• max drawdown
• impact of earnings overlay
• event type breakdown performance

Acceptance criteria to keep event type
Keep only event types that satisfy
• expectancy > 0.5R
• win rate > 55 percent
• sample size at least 200 events
If less sample, treat as experimental

Implementation plan in your existing HoneyDew pipeline
Add new steps, do not contaminate your current swing scanner.

New files
• stepA_events_ingest.py
• stepB_events_classify.py
• stepC_event_signals.py
• stepD_event_allocator.py
Outputs
• event_table.parquet
• event_signals_today.csv
• event_trade_sheet.csv
• event_orders.csv

Integration with your VWAP code
Reuse your existing AVWAP calculations for entry timing and trend health.

How to use HoneyDew components
• keep Step 3 VWAP behavior as validation
• ignore Step 5 breakout trigger logic for this strategy
• use Step 7 allocator style but modify stops and holding rules for events

Daily operational workflow
Evening after close
	1.	ingest new filings and announcements
	2.	classify events
	3.	generate signals for next day
	4.	allocate 2 to 6 trades max
	5.	write trade sheet and levels

Next day execution
	1.	check live price is not past entry by more than 1.5 percent
	2.	confirm spread reasonable
	3.	place stop entry or limit at VWAP pullback
	4.	do not chase

What you need from FactSet if you have it
FactSet makes 2 things easier
• earnings calendar for the overlay
• corporate actions metadata and clean event timestamps
But strategy remains viable without it using SEC + public announcements.

First version scope
Start with only 3 event types for v1 because they are easiest and robust
• index add or drop
• secondary offering priced
• ASR or buyback acceleration
Then add tender and M&A after v1 is stable.

Open questions to define in new chat
	1.	Broker constraints: per side commission vs round trip, ability to short, borrow availability
	2.	Market focus: US only or include Canada
	3.	Do you want to allow options as an overlay or equity only
	4.	Preferred holding horizon: 2 to 5 days or 2 to 10 days

End blueprint

⸻

If you paste this into a new chat, the next step should be: define v1 scope, write the event table schema exactly, then implement the first ingestion and classifier for one event type, starting with secondary offerings and index adds.