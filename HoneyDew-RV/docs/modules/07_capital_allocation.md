# 07 Capital Allocation (Step 7: ranking and portfolio selection)

## Objective
Do not trade everything that triggers.
Rank and select only the best opportunities given limited capital and attention.

## Inputs
- Step 6 trade outcomes (for research) OR Step 5 signals (for live candidate ranking)
- Step 1 ATS anomaly strength (institutional signal)
- Step 3 structure quality (compression, lane)
- Step 5 trigger quality (clean break, acceptance, volume expansion)

## What we rank on (conceptually)
- Structure quality
  - compression_score
  - lane preference (B_LATENT often preferred over already-extended)
- Trigger quality
  - acceptance present
  - vol_expansion present
  - not vwap pinned
- Expected move potential
  - range_pct vs ATR percent
- Institutional strength
  - ATS anomaly magnitude
  - venue breadth

## Output
- Prioritized list: top N trades to take
- Optional: allocation weights by confidence bucket

## Note
This module is where you enforce "few great trades" rather than "many mediocre trades".


# 07 Capital Allocation (Step 7: ranking and portfolio selection)

## Objective
Select a small number of the best opportunities and size them sensibly.
This step converts a pile of candidates into an actionable trade list.

Core principle:
- **Few great trades > many mediocre trades**

## When this runs
- **Backtest mode:** after Step 6 (you have realized outcomes, can evaluate ranking quality)
- **Live mode:** after Step 5 (you only have candidate features, must rank by quality proxies)

## Inputs
Minimum required (live):
- **Step 5 signals** (per ticker per signal_date):
  - `entry_signal`, `watch_signal`
  - `entry_regime`, `lane`, `compression_score`, `vol_persist_60d`
  - `accept_long`, `accept_short`
  - `vol_expansion`, `vwap_unpinned`, `vwap_dist_pct`
  - `range_high`, `range_low`, `range_pct`
  - `why`

Optional (recommended):
- **Step 1 ATS anomaly strength** (institutional activity):
  - `ats_z` or `ats_percentile` (vs own history)
  - `venue_count` (breadth)
  - `avg_trade_size` (block vs algo)

Backtest-only (evaluation):
- **Step 6 trades** for realized performance diagnostics:
  - `R`, `exit_reason`, `days_held`, `pnl`

## Output
Two deliverables:
1) **ranked_candidates.csv** (all candidates with a final score + components)
2) **trade_plan.csv** (top N trades with suggested sizing and priority)

Recommended output fields:
- `ticker`, `signal_date`
- `direction` (LONG/SHORT)
- `candidate_type` (ENTRY / WATCH)
- `final_score`
- `bucket` (A / B / C)
- `score_structure`, `score_trigger`, `score_institutional`, `score_risk`
- `range_pct`, `atr_pct` (if available), `vwap_dist_pct`
- `ats_z`, `venue_count` (if available)

## Candidate types
- **ENTRY candidate:** `entry_signal == 1`
  - Eligible for immediate execution in live trading
- **WATCH candidate:** `watch_signal == 1`
  - Not ready yet. Track it because it is close to a valid setup

Note:
- In the early version of the pipeline, watchlist may be sparse by design.

## Ranking philosophy
We rank by 4 things, in this order:
1) **Trigger quality** (did price prove the thesis?)
2) **Structure quality** (is the setup clean and compressing?)
3) **Institutional strength** (is there evidence of real participation?)
4) **Risk efficiency** (is the stop distance reasonable vs expected move?)

If any of these are missing, we use the available subset and set missing parts to 0.

## Scoring model (v1)
Use a simple weighted sum. Keep it explainable.

### 1) Trigger score (0 to 40)
Start from 0:
- +20 if `entry_signal == 1`
- +10 if `accept_long == 1` for LONG or `accept_short == 1` for SHORT
- +10 if `vol_expansion == 1`

Penalties:
- -10 if `vwap_unpinned == 0` (VWAP still pinning, low follow-through probability)

### 2) Structure score (0 to 30)
- `compression_score` mapped into 0 to 20.
  - Example mapping:
    - compression_score <= 10  -> 0
    - 10 to 40 -> linear to 20
    - >= 40 -> 20
- Lane bonus (0 to 10):
  - +10 for `B_LATENT`
  - +6 for `MID`
  - +2 for `A_EXPANDED`

Optional penalties (if present in `why`):
- -5 if `why` contains `no_tight_range`
- -5 if `why` contains `not_near_edge`

### 3) Institutional score (0 to 20)
If ATS metrics are available:
- ATS anomaly magnitude (0 to 15):
  - Example mapping using `ats_z`:
    - ats_z <= 1.5 -> 0
    - 1.5 to 4.0 -> linear to 15
    - >= 4.0 -> 15
- Venue breadth (0 to 5):
  - venue_count == 1 -> 0
  - venue_count 2 to 3 -> 3
  - venue_count >= 4 -> 5

If ATS metrics are not available:
- Institutional score = 0 (do not guess).

### 4) Risk efficiency score (0 to 10)
Goal: favor trades where the structure is tight enough to define risk.

Inputs:
- `range_pct` (always available from Step 5)
- `atr_pct` (if you compute ATR% in Step 2 or Step 6)

Rules:
- If `atr_pct` exists:
  - score = 10 if `range_pct <= 0.75 * atr_pct`
  - score = 5 if `range_pct <= 1.25 * atr_pct`
  - score = 0 otherwise
- If `atr_pct` does not exist:
  - score = 5 if `range_pct <= 0.12` else 0

### Final score
`final_score = trigger(0-40) + structure(0-30) + institutional(0-20) + risk(0-10)`

Interpretation:
- **80 to 100:** A bucket (take first)
- **60 to 79:** B bucket (take if capacity)
- **< 60:** C bucket (usually skip)

## Portfolio selection rules (live)
After scoring, apply these constraints:

1) **Max positions**
- Default: 3 to 7 open positions

2) **Diversification constraint**
- No more than 1 to 2 trades from the same sector/theme (if you have sector tags)
- If you do not have sector data: enforce a soft rule to avoid highly correlated ETFs or obvious duplicates

3) **Direction balance**
- If market regime (Step 4) is bullish:
  - prefer LONGs; SHORTs need higher score threshold
- If bearish:
  - prefer SHORTs; LONGs need higher score threshold

4) **Execution priority**
- Execute ENTRY candidates first
- WATCH candidates only become ENTRY when Step 5 confirms a trigger on a later day

## Backtest evaluation rules
When Step 6 outcomes exist, use them to check whether the ranking works.

Minimum diagnostics to log:
- Mean R and median R by score bucket (A/B/C)
- Win rate by bucket
- R distribution by exit_reason
- Compare top-N vs all candidates

If A bucket does not outperform B and C:
- Recheck the trigger score (acceptance + vol expansion logic)
- Recheck risk floor logic in Step 6 (to avoid distorted R)

## Notes and guardrails
- This step is intentionally simple. It is a decision layer, not ML.
- Do not optimize weights too early.
- If the pipeline produces too few A/B candidates, that is acceptable. The system is allowed to do nothing.