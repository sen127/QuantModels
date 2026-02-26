Below is the expanded, fully concrete, quant-grade specification you asked for.
It stays short and dense, no fluff, no filler.
This is the complete input → logic → output system to build the Forced-Flow strategy cleanly and robustly.

This is exactly how a Citadel, DE Shaw, or PDT junior quant would structure the first production prototype.

⸻

0. SYSTEM STRUCTURE (TOP LEVEL)

forcedflow/
    ├── data/
    │     ├── raw/
    │     ├── processed/
    │     └── logs/
    ├── modules/
    │     ├── ingest/
    │     ├── classify/
    │     ├── signals/
    │     ├── allocate/
    │     └── utils/
    ├── scripts/
    └── outputs/


⸻

1. DATA INPUTS (SPECIFIED)

1.1 SEC filings (raw input)

Pull the daily index only:

Fields captured:
	•	cik
	•	company
	•	form_type
	•	filing_date
	•	accession
	•	primary_doc_url
	•	description_title

Then keyword-gate before fetching full text.

Keyword groups

Secondary offering:
“underwritten”, “public offering”, “common stock”, “424B”, “prospectus supplement”, “priced at”, “shares of common”

ASR / Buyback accel:
“accelerated share repurchase”, “ASR”, “repurchase agreement”, “bank counterparty”

Tender:
“tender offer”, “Dutch auction”, “issuer tender”, “SC TO-I”, “SC TO-T”

M&A:
“agreement and plan of merger”, “definitive agreement”, “acquisition”

Only fetch full text if any keyword hits.

⸻

1.2 Index announcements

Inputs:
	•	S&P press releases
	•	Nasdaq compliance notices
	•	Russell membership updates

Fields:
	•	index_name
	•	ticker
	•	add_or_drop
	•	effective_date
	•	announce_date

⸻

1.3 ETF holdings

Inputs:
	•	iShares CSV holdings
	•	SPDR CSV
	•	Vanguard CSV

Fields:
	•	fund
	•	date
	•	ticker
	•	weight_old
	•	weight_new

⸻

1.4 OHLCV (Tiingo/Polygon/Yahoo)

Fields:
	•	date
	•	open
	•	high
	•	low
	•	close
	•	volume
	•	avg_volume_20d
	•	adv_usd

⸻

2. MODULE A — EVENT INGEST (DETAILED)

Input:
	•	SEC daily index
	•	Index provider announcements
	•	ETF holdings diffs

Logic:
	1.	Filter by form_type:
only keep:
8-K, 424B*, S-1, S-3, prospectus supplement, SC TO-I, SC TO-T, 425
	2.	Keyword gate (title only) to reduce load.
	3.	Fetch full text only for remaining filings.
	4.	Parse company ticker using cik lookup API.
	5.	Save raw structured rows.

Output:

data/processed/event_raw.parquet

Columns:
	•	ticker
	•	form_type
	•	full_text
	•	announce_date
	•	primary_doc_url
	•	cik
	•	raw_keywords_hit
	•	status (“RAW”)

⸻

3. MODULE B — EVENT CLASSIFICATION (DETAILED)

Input:

event_raw.parquet
OHLCV + market cap
Index announcements
ETF holding diffs

Classification Rules:

3.1 Secondary Offering (FOLLOW_ON)

Triggered if:
	•	form_type starts with 424B OR
	•	text contains “underwritten public offering” OR
	•	“we are offering” and “shares”

Extract:
	•	offering_size_shares
	•	offering_price
	•	gross_proceeds
	•	underwriter list
	•	discount_to_close = (close - offering_price) / close
	•	offering_size_pct = offering_usd / market_cap

Direction:
	•	SELL_FLOW

Flow window:
	•	1 to 5 days

Strength score:

score = 
  (offering_size_pct * 40) +
  ((-discount_to_close) * 30) +
  (underwriter_tier * 30)

Confidence:
	•	HIGH if price extracted and size extracted
	•	MED otherwise

⸻

3.2 ATM_PRICED

Triggered if text contains “at-the-market” AND “sales of shares”.

Direction: SELL_FLOW
Flow window: variable but usually weak unless large
Strength: offering_size_pct * 50

⸻

3.3 ASR / BUYBACK_ACCEL

Triggered if:
	•	text includes “accelerated share repurchase” or “ASR”

Direction: BUY_FLOW
Flow window: 3 to 15 days
Strength:

authorization_pct = buyback_usd / market_cap
score = authorization_pct * 100


⸻

3.4 Index Add / Drop

Inputs: index announcements

Direction:
	•	add → BUY_FLOW
	•	drop → SELL_FLOW

flow_to_adv:

flow_to_adv = abs(index_weight_change * index_AUM) / adv_usd

Strength:

score = 
    (index_importance * 50) +
    (flow_to_adv * 50)


⸻

3.5 Tender (TENDER)

Parse:
	•	tender_price
	•	expiration_date

Direction: BUY_FLOW
(Price gravitates upward toward tender price)

Strength:

spread = (tender_price - close) / close
score = spread * 100


⸻

Output:

event_table.parquet

Columns:
	•	ticker
	•	event_type
	•	direction
	•	announce_date
	•	effective_date
	•	expected_flow_window
	•	strength_score
	•	confidence
	•	parsed_fields (json)

⸻

4. MODULE C — SIGNAL GENERATION

Input:

event_table.parquet
OHLCV
AVWAP function from HoneyDew

Filters:

price between 5 and 200
ADV > 5M USD
spread < 20 bps
not within earnings window (days_to_earnings < -1 or > 2)
size only if days_to_earnings <= 7


⸻

Signal Rules (Entry Models)

Model 1 — VWAP Pullback (continuation long)

Requirements:
	•	Day0 volume > 1.8 * 20d volume
	•	direction = BUY_FLOW

Entry:

entry_level = AVWAP_day0

Stop:

stop = min(event_day_low - buffer, AVWAP_day0 - buffer)
buffer = max(0.5*ATR, 0.003*price)

Targets:

target1 = entry + 1R
target2 = entry + 2R


⸻

Model 2 — Break Day0 High/Low

Trigger:
	•	if price closes above event day high → LONG
	•	if closes below event day low → SHORT

Entry next day:

entry_level = event_day_high (long) or event_day_low (short)
stop = event_day_midpoint


⸻

Model 3 — Mean Reversion (tenders / M&A)

Entry when:

spread_to_tender >= 0.02 and <= 0.12
price stability 2 candles

Stop:

below local 3-day low

Target:

tender_price


⸻

Output:

event_signals_today.csv

Columns:
	•	ticker
	•	side
	•	entry_level
	•	stop_level
	•	target1
	•	target2
	•	time_stop_days
	•	event_type
	•	confidence

⸻

5. MODULE D — ALLOCATOR (TOP-TIER LOGIC)

Input:
event_signals_today.csv

Ranking score:

rank_score =
    0.5 * strength_score +
    0.3 * confidence_weight +
    0.2 * flow_to_ADV_weight

Confidence weights:
	•	HIGH = 1.0
	•	MED = 0.7
	•	LOW = 0.3

Risk rules:

risk_per_trade = 0.5% to 1.0%
max_positions = 6
max_sector_exposure = 1.5%
skip if earnings within 1 day
size_down if earnings in 3-7 days

Output:
	•	event_trade_sheet.csv
	•	event_orders.csv

⸻

6. LOGGING + ERROR HANDLING (CITADEL STYLE)

Every module writes structured logs:

data/logs/YYYYMMDD_ingest.log
data/logs/YYYYMMDD_classify.log
data/logs/YYYYMMDD_signals.log
data/logs/YYYYMMDD_allocate.log

Log format:
	•	timestamp
	•	module
	•	ticker
	•	action
	•	fields extracted
	•	errors with traceback
	•	performance timing (ms)

Any malformed filing → log + skip.

⸻

7. WHAT YOU GET OVER IT ALL (WHY THIS WORKS)

The system continuously extracts:
• events that force funds to trade
• the direction of that forced flow
• the time window those flows operate
• the volume-pressure imbalance
• the best daily entry price using AVWAP

This is the institutional flow-follower system you wanted.
It is stable, low noise, and scalable.
