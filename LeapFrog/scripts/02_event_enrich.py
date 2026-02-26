"""Step 02: Event Enrichment (SEC)
Enriches events in LeapFrog/data/outputs/step01_latest.parquet using SEC EDGAR.
Outputs: LeapFrog/data/outputs/step02_latest.parquet
"""

import argparse
import pandas as pd
from pathlib import Path
from datetime import datetime, timezone
import os

from LeapFrog.lib import io_utils, logging_utils, sec_ingest, event_classify, ticker_resolver

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=str, default="LeapFrog/data/outputs/step01_latest.parquet")
    parser.add_argument("--output", type=str, default="LeapFrog/data/outputs/step02_latest.parquet")
    parser.add_argument("--force", action="store_true", help="Force enrichment even if already enriched")
    args = parser.parse_args()

    log = logging_utils.get_logger("LeapFrog/data/logs/02_event_enrich.log")
    
    df = io_utils.read_parquet(args.input)
    if df is None or df.empty:
        log(message="Input step01_latest is empty.")
        empty_df = pd.DataFrame()
        io_utils.write_parquet(empty_df, args.output)
        io_utils.write_step_artifacts(empty_df, "step02")
        return
    
    sec_index_path = "LeapFrog/data/processed/sec_index_all.parquet"
    sec_index = None
    if os.path.exists(sec_index_path):
        sec_index = io_utils.read_parquet(sec_index_path)
        if sec_index is not None:
            sec_index['cik_norm'] = sec_index['cik'].astype(str).str.lstrip('0').str.zfill(10)
    
    if sec_index is None:
        log(message="SEC index not found, skipping enrichment.")
        # Still write step02 artifacts even if no enrichment happened
        io_utils.write_step_artifacts(df, "step02")
        return

    enriched_count = 0
    for idx, row in df.iterrows():
        category = row.get('event_category')
        if category not in ['follow_on', 'atm', 'private_placement']:
            continue
            
        if not args.force and pd.notnull(row.get('amount_usd')) and pd.notnull(row.get('form_type_hint')):
            continue
            
        ticker = row.get('ticker')
        if not ticker:
            continue
            
        cik = ticker_resolver.resolve_cik_from_ticker(ticker)
        if not cik:
            continue
            
        ts = pd.to_datetime(row['event_time_utc'])
        event_date = ts.strftime('%Y-%m-%d')
        
        matches = sec_index[
            (sec_index['cik_norm'] == cik) & 
            (sec_index['filed_at_utc'] == event_date) &
            (sec_index['form_type'].str.startswith(('424B', '8-K')))
        ]
        
        if matches.empty:
            continue
            
        matches = matches.sort_values('form_type', ascending=False)
        match = matches.iloc[0]
        
        log(message=f"Enriching {ticker} ({cik}) on {event_date} using {match['form_type']}")
        
        source_url = match.get('primary_doc_url') or match.get('filing_url') or match.get('filename')
        if not source_url:
            continue
            
        try:
            text = sec_ingest.fetch_filing_text(source_url)
            parsed = event_classify.parse_followon(text)
            
            df.at[idx, 'form_type_hint'] = match['form_type']
            df.at[idx, 'filing_text'] = text # Store for classification step
            if pd.isnull(row.get('amount_usd')) and parsed.get('gross_proceeds_usd'):
                df.at[idx, 'amount_usd'] = parsed['gross_proceeds_usd']
            
            enriched_count += 1
        except Exception as e:
            log(message=f"Enrichment error for {ticker}: {e}")
        
    log(message=f"Successfully enriched {enriched_count} events.")
    io_utils.write_parquet(df, args.output)
    io_utils.write_step_artifacts(df, "step02")

if __name__ == "__main__":
    main()
