import pandas as pd
import os
import datetime as dt

def generate_survival_report():
    print(">>> Generating LeapFrog Pipeline Survival Report (Recent Window)")
    
    s1_path = "LeapFrog/data/outputs/step01_latest.parquet"
    s3_path = "LeapFrog/data/outputs/step03_latest.parquet"
    sig_path = "LeapFrog/data/outputs/step04_latest.parquet"
    rej_path = "LeapFrog/data/outputs/step04_rejects_latest.parquet"
    
    if not os.path.exists(s1_path): return print("Step 01 missing.")
    
    df1 = pd.read_parquet(s1_path)
    df3 = pd.read_parquet(s3_path) if os.path.exists(s3_path) else pd.DataFrame()
    df_sig = pd.read_parquet(sig_path) if os.path.exists(sig_path) else pd.DataFrame()
    df_rej = pd.read_parquet(rej_path) if os.path.exists(rej_path) else pd.DataFrame()
    
    df1['event_time_utc'] = pd.to_datetime(df1['event_time_utc'], errors='coerce')
    cutoff = pd.Timestamp.utcnow() - pd.Timedelta(days=3)
    df_recent = df1[df1['event_time_utc'] >= cutoff].copy()
    
    report = []
    for _, r in df_recent.iterrows():
        eid = r['event_id']
        ticker = r.get('ticker') or r.get('ticker_raw', 'UNK')
        status = "KILLED @ INGEST"; reason = "Filtered out early"
        
        if not df3.empty and eid in df3['event_id'].values:
            status = f"CLASSIFIED ({df3[df3['event_id']==eid].iloc[0]['event_type']})"
            if not df_rej.empty and eid in df_rej['event_id'].values:
                status = "KILLED @ SIGNAL GEN"; reason = df_rej[df_rej['event_id']==eid].iloc[0]['reason']
            if not df_sig.empty and eid in df_sig['event_id'].values:
                status = f"PASSED ({df_sig[df_sig['event_id']==eid].iloc[0]['signal_state']})"; reason = "Met Criteria"

        report.append({"Ticker": ticker, "Status": status, "Reason": reason, "Headline": r['headline'][:50]})

    rdf = pd.DataFrame(report)
    print(f"\nScanning last 72 hours of events ({len(rdf)} total):")
    print(rdf.drop_duplicates(subset=["Ticker", "Status"]).to_string(index=False))

if __name__ == "__main__":
    generate_survival_report()
