"""
Central ingestion script for FactSet Email Alerts.
Scrapes emails from local Mail app, parses them, and stores them in a central Parquet repository.
"""

import sys
import os
import re
import pandas as pd
from datetime import datetime
import logging

# Add project root to path
PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from market_data.utilities.apple_mail_client import AppleMailClient

# Setup simple logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

OUTPUT_DIR = os.path.join(PROJECT_ROOT, "market_data/raw/news/emails")
OUTPUT_FILE = os.path.join(OUTPUT_DIR, "factset_alerts_master.parquet")

def extract_tickers(text):
    """
    Extracts tickers from FactSet email text.
    Common pattern: (TICKER-REGION) or just TICKER-US usually in parens.
    """
    if not text:
        return []
    # Regex for (ABCD-US) or (ABC.D-US)
    # Matches (SYMBOL-REGION)
    matches = re.findall(r'\(([A-Z0-9\.]+-[A-Z]{2})\)', text)
    return list(set(matches)) # Unique

import argparse

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=100, help="Max messages to fetch")
    args = parser.parse_args()

    logger.info("Starting FactSet Email Ingestion...")
    
    # 1. Initialize Client
    client = AppleMailClient(account_name="Bocconi")
    
    # 2. Fetch Emails
    logger.info(f"Fetching up to {args.limit} emails from 'factset.com'...")
    messages = client.fetch_messages(sender_contains="factset.com", limit=args.limit)
    
    if not messages:
        logger.info("No messages found.")
        return

    logger.info(f"Fetched {len(messages)} raw messages.")
    
    # 3. Parse and Enhance
    parsed_data = []
    for msg in messages:
        tickers = extract_tickers(msg['subject'] + " " + msg['content'])
        
        parsed_data.append({
            "event_id": f"fs_email:{msg['msg_id']}",
            "source": "FACTSET_EMAIL",
            "headline": msg['subject'],
            "body": msg['content'],
            "tickers": tickers,
            "received_at": msg['received_at'],
            "sender": msg['sender'],
            "ingested_at": msg['ingested_at_utc']
        })

    new_df = pd.DataFrame(parsed_data)
    
    # 4. Load Existing Data & Deduplicate
    if os.path.exists(OUTPUT_FILE):
        try:
            existing_df = pd.read_parquet(OUTPUT_FILE)
            logger.info(f"Loaded {len(existing_df)} existing events.")
            
            # Combine
            combined_df = pd.concat([existing_df, new_df], ignore_index=True)
            
            # Deduplicate by event_id
            combined_df.drop_duplicates(subset=["event_id"], keep="last", inplace=True)
            
            # Save
            combined_df.to_parquet(OUTPUT_FILE)
            new_count = len(combined_df) - len(existing_df)
            logger.info(f"Ingestion complete. Added {new_count} new events. Total: {len(combined_df)}")
            
        except Exception as e:
            logger.error(f"Error reading/writing master file: {e}")
    else:
        # First run
        os.makedirs(OUTPUT_DIR, exist_ok=True)
        new_df.to_parquet(OUTPUT_FILE)
        logger.info(f"Created new master file with {len(new_df)} events.")

    # 5. Optional: Print top 5 for verification
    if not new_df.empty:
        print("\n--- Recent Alerts ---")
        print(new_df[['received_at', 'headline', 'tickers']].head(5).to_string())
        print("---------------------\n")

if __name__ == "__main__":
    main()
