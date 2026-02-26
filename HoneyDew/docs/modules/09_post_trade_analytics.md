# 09 Post-Trade Analytics (Step 9: performance diagnosis and learning loop)

## 1) Objective  
Step 9 exists to evaluate closed trades only, normalize outcomes in R units, and extract repeatable insights without changing historical decisions. It serves as a diagnostic and learning phase to understand trade performance after the fact.

## 2) What Step 9 does  
Given a set of CLOSED trades, this module computes diagnostics at multiple levels:  
- Trade level  
- Lane level  
- Regime level  
- Portfolio snapshot level (non-optimized)  

Step 9 never generates signals or changes position sizing. It strictly analyzes completed trades to inform future decisions.

## 3) Inputs  
- Closed trades CSV (from broker or Step 8 backtest output)  
  Required columns:  
  - ticker  
  - side  
  - entry_date  
  - exit_date  
  - entry_price  
  - exit_price  
  - shares  
  - risk_per_share  
  - exit_reason  
  - lane / lane_norm  
  - entry_regime  

- Optional join keys:  
  - Step 5 metadata (watch_score, action_tier)  
  - Step 4 regime snapshot at entry  

## 4) Outputs  
Step 9 produces analytics tables, not orders:  
- Per-trade analytics (R, holding days, MAE/MFE)  
- Aggregated summaries by:  
  - lane  
  - regime  
  - exit_reason  
- Rolling equity curve expressed in R units  
- Drawdown statistics based on R  

## 5) Core metrics (definitions)  
- **R_multiple**: The profit or loss of a trade expressed as a multiple of the initial risk (R).  
- **Expectancy**: The average R_multiple expected per trade over time.  
- **Win rate**: The proportion of trades that are profitable (R_multiple > 0).  
- **Average win (R)**: The mean R_multiple of winning trades.  
- **Average loss (R)**: The mean R_multiple of losing trades (negative values).  
- **Payoff ratio**: Ratio of average win to average loss in absolute terms.  
- **Max drawdown (R)**: The largest peak-to-trough decline in cumulative R during the period.  
- **Time-in-trade (days)**: The holding period measured in calendar days from entry to exit.  

## 6) Policy principles  
- No hindsight optimization  
- No parameter fitting  
- No position resizing retroactively  
- Statistics are descriptive, not prescriptive  

## 7) Analytics views (v1)  

### Trade-level diagnostics  
Detailed statistics per trade including R_multiple, holding period, maximum adverse excursion (MAE), and maximum favorable excursion (MFE).

### Lane-level performance  
Aggregated metrics and distributions segmented by trade lanes to identify strengths and weaknesses.

### Regime-conditional performance  
Performance breakdown conditioned on market regimes at trade entry.

### Exit-reason attribution  
Analysis of outcomes grouped by exit_reason to understand trade termination drivers.

## 8) What Step 9 explicitly avoids  
- Markowitz optimization  
- Beta targeting  
- Correlation matrices  
- Forward-looking signals  

## 9) How Step 9 feeds future steps  
Step 9 produces evidence used later for:  
- Step 10+ strategy-level capital allocation caps  
- Lane weighting decisions  
- Risk governance and policy adjustments  

## 10) Notes  
- Step 9 requires real closed trades for validity  
- Small sample sizes should not drive decisions  
- This is the boundary between Phase 1 (development) and Phase 2 (live adaptation)
