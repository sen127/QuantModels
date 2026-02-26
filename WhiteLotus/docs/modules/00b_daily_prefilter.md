### File: `docs/modules/wl_00b_prefilter_universe.md`

```markdown
# Module 00b: Prefilter Universe

**Script:** `wl_00b_prefilter_universe.py`  
**Type:** Scanner / Filter  
**Frequency:** Daily (Market Open or Close)  

## 1. Overview
The "Fast Scan." This module iterates through the entire `universe.txt` (500+ tickers) and performs a cheap, lightweight check to identify tickers with "Unusual Institutional Footprints." 

It acts as a funnel: converting a massive list of tickers into a focused "Candidate List" (~200 names) for the heavier downstream processes.

## 2. Core Logic (The Quant Gates)
The script pulls a "slice" of the option chain (Near-the-Money strikes only) and applies the following institutional gates:

### A. The Liquidity Gate
* **Min Total OI:** Must have > `min_oi` (default 500) contracts open near-the-money.
* **Min Slice Size:** Must have valid quotes for > `min_option_ids` (default 20) strikes.

### B. The "Ghost Killer" (Two-Sided Participation)
* **Min Side OI:** The *smaller* side (Calls or Puts) must have at least `min_side_oi` (default 200).
    * *Purpose:* Rejects "Buyout Ghosts" (10,000 Calls / 0 Puts) which are statistically noisy.
* **Whale Exception:** If one side is >3x the threshold AND Volume is >3x, the ticker is forced through (assumed High Conviction).

### C. The Scoring Engine
Calculates a `prefilter_score` (0-100+) to rank candidates:
1.  **Size:** Log-normalized Total OI and Volume.
2.  **Imbalance:** Rewards directional skew (Calls > Puts).
3.  **Balance Haircut:** Penalizes extreme 100/0 skew using `(0.6 + 0.4 * balance)`.
4.  **Concentration:** Rewards tickers where OI is focused on specific "Wall" strikes.

## 3. Inputs
* `config/universe.txt`: Master list of tickers.
* `config/tickers.txt`: (Optional) Manual override list.
* **Questrade API:** Live quotes (Spot + Option Slice).

## 4. Outputs
* `data/processed/candidates/YYYY-MM-DD/HHMMSS/candidates.csv`: Full metrics for passing tickers.
* `data/processed/candidates/YYYY-MM-DD/HHMMSS/scan.csv`: Metrics for ALL scanned tickers (including rejects).
* `data/processed/candidates/YYYY-MM-DD/HHMMSS/candidates.txt`: Simple newline list of passing tickers (used by Step 00).
* `data/processed/candidates/YYYY-MM-DD/HHMMSS/manifest.json`: Run metadata and parameters.

## 5. CLI Parameters
| Argument | Default | Description |
| :--- | :--- | :--- |
| `--mode` | `both` | Source list (`universe`, `manual`, or `both`). |
| `--top-n` | `300` | Max number of candidates to output. |
| `--min-oi` | `500.0` | Minimum Total OI (Calls + Puts) near spot. |
| `--min-side-oi` | `200.0` | Min OI required on the weak side (Ghost Killer). |
| `--min-total-vol` | `50.0` | Min Volume required (skipped if `--allow-zero-vol`). |
| `--allow-zero-vol` | `False` | Set this flag for Weekend/Holiday scans. |
| `--near-pct` | `0.05` | Strike width to scan (+/- 5% of Spot). |

## 6. Usage Examples

**Standard Weekday Run:**
```bash
python3 scripts/wl_00b_prefilter_universe.py \
  --date today \
  --mode universe \
  --min-oi 3000 \
  --min-side-oi 200 \
  --top-n 200