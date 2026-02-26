import os
import re
import pandas as pd
from pathlib import Path
from datetime import datetime
import glob

def find_factset_emails(mail_dir="~/Library/Mail/V10"):
    """
    Search for FactSet alert emails in the local macOS Mail directory.
    """
    path = os.path.expanduser(mail_dir)
    # Search for .emlx files containing FactSet_Alerts
    # Note: We use grep to find them quickly rather than walking everything in Python
    cmd = f'grep -rl "FactSet_Alerts@factset.com" {path} --include="*.emlx"'
    files = os.popen(cmd).read().splitlines()
    return files

def parse_factset_catalyst(email_path):
    """
    Parse a single .emlx file for Ticker and Date.
    This is a stub - will need adjustment based on real FactSet email formatting.
    """
    with open(email_path, 'r', encoding='utf-8', errors='ignore') as f:
        content = f.read()
    
    # Example regex patterns - ADJUST THESE based on actual email body
    # Looking for common biotech patterns or explicit FactSet labels
    ticker_match = re.search(r'([A-Z]{1,5})[:\s]', content)
    date_match = re.search(r'(\d{1,2}-[A-Za-z]{3}-\d{4})', content) # e.g. 3-Feb-2026
    
    if ticker_match and date_match:
        return {
            'ticker': ticker_match.group(1),
            'event_date': date_match.group(1),
            'source_file': email_path,
            'ingested_at': datetime.now().isoformat()
        }
    return None

def main():
    print("Starting SnowFlake local mail ingestion...")
    emails = find_factset_emails()
    print(f"Found {len(emails)} potential FactSet alerts.")
    
    found_catalysts = []
    for emlx in emails[:20]: # Check last 20 for testing
        data = parse_factset_catalyst(emlx)
        if data:
            found_catalysts.append(data)
            
    if found_catalysts:
        df = pd.DataFrame(found_catalysts)
        output_path = Path("SnowFlake/data/raw/catalyst_calendar.csv")
        output_path.parent.mkdir(parents=True, exist_ok=True)
        df.to_csv(output_path, index=False)
        print(f"Ingested {len(found_catalysts)} catalysts to {output_path}")
    else:
        print("No valid catalysts parsed from emails yet. (Check regex patterns in script)")

if __name__ == "__main__":
    main()
