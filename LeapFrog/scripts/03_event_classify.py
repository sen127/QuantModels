"""Step 03: Event Classify -> Signals
Reads LeapFrog/data/outputs/step01_latest.parquet
Outputs: LeapFrog/data/outputs/step03_latest.parquet
"""

import argparse
import pandas as pd
from pathlib import Path
from datetime import datetime, timezone

from LeapFrog.lib import io_utils, logging_utils, date_utils, event_classify

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=str, default="LeapFrog/data/outputs/step01_latest.parquet")
    parser.add_argument("--output", type=str, default="LeapFrog/data/outputs/step03_latest.parquet")
    args = parser.parse_args()

    log = logging_utils.get_logger("LeapFrog/data/logs/03_event_classify.log")
    
    raw_df = io_utils.read_parquet(args.input)
    if raw_df is None or raw_df.empty:
        log(message=f"Input {args.input} is empty.")
        empty_df = pd.DataFrame()
        io_utils.write_parquet(empty_df, args.output)
        io_utils.write_step_artifacts(empty_df, "step03")
        return
    
    table_rows = []
    for _, r in raw_df.iterrows():
        eid = r['event_id']
        ticker = r['ticker']
        if not ticker: continue
        
        headline = str(r.get('headline', ''))
        body = str(r.get('body_text', ''))
        filing = str(r.get('filing_text', ''))
        
        res = event_classify.classify_event(headline, body, filing)
        
        ts_str = r.get('event_time_utc')
        if ts_str:
            ts = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
            announce_date = date_utils.nyse_trade_date(ts)
        else:
            announce_date = None

        row = {
            "event_id": eid,
            "ticker": ticker,
            "cik": r.get('cik'),
            "announce_date": announce_date,
            "source": r.get('source'),
            "source_ref": r.get('source_ref'),
            "form_type": r.get('form_type') or res.get('form_type_hint'),
            
            "event_family": res['event_family'],
            "event_type": res['event_type'],
            "structure": res['structure'],
            "confidence": res['confidence'],
            "reasons": res['reasons'],
            
            "offering_price": res['terms']['offering_price'],
            "shares_offered": res['terms']['shares_offered'],
            "gross_proceeds_usd": res['terms']['gross_proceeds_usd'],
            "offering_usd": res['offering_usd'],
            "headline": headline
        }
        row.update(res['flags'])
        table_rows.append(row)
        
    if not table_rows:
        log(message="No valid tickers/events to classify.")
        empty_df = pd.DataFrame()
        io_utils.write_parquet(empty_df, args.output)
        io_utils.write_step_artifacts(empty_df, "step03")
        return

    table_df = pd.DataFrame(table_rows)
    
    # Load existing table to merge/dedupe
    existing_table = io_utils.read_parquet(args.output)
    if existing_table is not None and not existing_table.empty:
        table_df = pd.concat([table_df, existing_table]).drop_duplicates(subset=["event_id"], keep='first')

    log(message=f"Classified {len(table_df)} events into step03_latest.")
    io_utils.write_step_artifacts(table_df, "step03")

    # Update event_state
    state_path = "LeapFrog/data/processed/event_state.parquet"
    state_df = io_utils.read_parquet(state_path)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    
    if state_df is None or state_df.empty:
        # Create fresh state from table_df
        state_df = table_df[['event_id', 'ticker']].copy()
        state_df['status'] = 'CLASSIFIED'
        state_df['created_utc'] = now
        state_df['last_updated_utc'] = now
    else:
        # Update existing and add missing
        classified_ids = set(table_df['event_id'])
        
        # Mark existing as CLASSIFIED
        state_df.loc[state_df['event_id'].isin(classified_ids), 'status'] = 'CLASSIFIED'
        state_df.loc[state_df['event_id'].isin(classified_ids), 'last_updated_utc'] = now
        
        # Add new event_ids that aren't in state_df
        existing_ids = set(state_df['event_id'])
        new_ids = classified_ids - existing_ids
        if new_ids:
            new_state_rows = table_df[table_df['event_id'].isin(new_ids)][['event_id', 'ticker']].copy()
            new_state_rows['status'] = 'CLASSIFIED'
            new_state_rows['created_utc'] = now
            new_state_rows['last_updated_utc'] = now
            state_df = pd.concat([state_df, new_state_rows], ignore_index=True)
            
    io_utils.write_parquet(state_df, state_path)

if __name__ == "__main__":
    main()
