"""ETF holdings ingest helpers.
- Pull iShares/SPDR/Vanguard holdings
- Compute day-over-day diffs
"""

def fetch_holdings(date_str: str, fund: str):
    raise NotImplementedError


def compute_diffs(df):
    raise NotImplementedError
