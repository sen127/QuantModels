# Module 00a: Universe Generation

**Script:** `wl_00a_universe_update.py` (or manual process)  
**Type:** Configuration / Maintenance  
**Frequency:** Monthly or Quarterly (Expiration cycles)

## 1. Overview
The foundation of the WhiteLotus pipeline. This module generates the master list of "Optionable" tickers that the system will monitor. It filters the entire stock market down to a liquid subset to prevent wasting API calls on illiquid names.

## 2. Core Logic
- **Source:** Fetches all symbols from CBOE or Questrade.
- **Filters:**
  - **Price:** > $5.00 (Removes penny stocks).
  - **Avg Volume:** > 1,000,000 shares/day (Ensures underlying liquidity).
  - **Optionable:** Must have a valid option chain.
- **Exclusions:** Removes ETFs (if strictly equity focused) or Indices (if strictly single-name).

## 3. Inputs
- None (Queries Exchange API).

## 4. Outputs
- `config/universe.txt`: A clean, newline-separated list of tickers (e.g., `AAPL`, `NVDA`, `TSLA`).

## 5. Usage
```bash
# Example (if script exists)
python3 scripts/wl_00a_universe_update.py --min-volume 1000000