LeapFrog pipeline flow (current scripts)

This reflects the actual scripts in `LeapFrog/scripts` today.

STEP 00A — SEC DAILY INDEX
Script: `00a_sec_daily_index.py`
Inputs: SEC EDGAR daily-index (master.YYYYMMDD.idx)
Outputs:
- `LeapFrog/data/processed/sec_index_today.parquet` (overwritten each run)
- `LeapFrog/data/processed/event_state.parquet` (append/update)
Purpose: enumerate filings for a date and record metadata.

STEP 01 — EVENT INGEST
Script: `01_event_ingest.py`
Input: `LeapFrog/data/processed/sec_index_today.parquet`
Outputs:
- `LeapFrog/data/processed/event_raw.parquet`
- `LeapFrog/data/processed/event_state.parquet` (status PARSED/SKIPPED)
Purpose: download filing text, keyword gate, store raw events.

STEP 02 — EVENT CLASSIFY
Script: `02_event_classify.py`
Input: `LeapFrog/data/processed/event_raw.parquet`
Outputs:
- `LeapFrog/data/processed/event_table.parquet`
- `LeapFrog/data/processed/event_state.parquet` (status CLASSIFIED/SKIPPED)
Purpose: parse/classify follow-on offerings and compute features.

STEP 03 — SIGNAL GENERATION
Script: `03_signal_generation.py`
Inputs:
- `LeapFrog/data/processed/event_table.parquet`
- OHLCV + ADV + ATR + market cap
Outputs:
- `LeapFrog/data/outputs/event_signals_today.csv`
- `LeapFrog/data/processed/event_state.parquet` (status SIGNALLED)
Purpose: produce trade signals from classified events.

STEP 04 — ALLOCATOR
Script: `04_allocator.py`
Input: `LeapFrog/data/outputs/event_signals_today.csv`
Outputs:
- `LeapFrog/data/outputs/event_trade_sheet.csv`
- `LeapFrog/data/outputs/event_orders.csv`
Purpose: rank signals and size trades.

STEP 05 — RUNNER
Script: `05_run_all.py`
Runs: 00a → 01 → 02 → 03 → 04
Outputs: `LeapFrog/data/logs/json/run_manifest_YYYYMMDD.json`

OPTIONAL
- `00b_index_announcements.py` (index announcements ingest)
- `00c_etf_holdings.py` (ETF holdings ingest)
- `06_run_history.py` (historical runner)


Full pipeline explained like you are 5 years old

1. SEC says: “Here are all the documents filed today.”

This is sec_index_today.parquet.

It’s just a list:
	•	CIK
	•	form type
	•	URL to the filing
	•	date

Think of this as:
“Teacher gives you a list of homework sheets available today.”

⸻

2. 01_event_ingest = You pick up only the useful papers

You go through the list.
For each filing:
	•	Is it a type we care about?
(424B2, 424B5, S-3, F-3, etc)
	•	Download the file
	•	Read the text
	•	If promising → save it
	•	Mark event_state = PARSED
	•	If irrelevant → mark SKIPPED

This is like:
“You download the homework sheets that look like math homework.”

⸻

3. 02_event_classify = You read the paper and extract the math problem

From the filing text, this step extracts:
	•	the ticker
	•	offering size
	•	offering price
	•	date
	•	offering type
	•	discount
	•	etc

This becomes event_table.parquet.

This is like:
“You write down the actual math problem on a clean sheet of paper.”

⸻

4. 03_signal_generation = You decide the trading signal

Using:
	•	price
	•	ADV
	•	market cap
	•	volatility
	•	offering size %

You generate:
	•	buy or sell
	•	entry price
	•	stop
	•	targets

Saved to:
event_signals_today.csv

This is like:
“You solve the math problem and write the answer.”

⸻

5. 04_allocator = final trade order

This builds the actual order size.

This is like:
“You put the solved problem into your homework folder.”
