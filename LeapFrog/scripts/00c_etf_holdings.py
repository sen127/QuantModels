"""Step 00c: Pull ETF holdings and compute diffs (UTC).
Inputs:
- iShares CSV holdings
- SPDR CSV holdings
- Vanguard CSV holdings
Rules:
- Build deterministic event_id (etf:{fund}:{ticker}:{asof_date})
- Append-only writes + upsert on event_id
Outputs:
- data/processed/etf_holdings.parquet
- data/processed/etf_holdings_diff.parquet
- data/processed/event_state.parquet
"""

def main() -> None:
    raise NotImplementedError("TODO: implement ETF holdings ingest and diff")


if __name__ == "__main__":
    main()
