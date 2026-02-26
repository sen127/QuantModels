import duckdb
import os
import pandas as pd
from datetime import datetime

# Paths
RAW_OPTIONS = 'market_data/wrds/options/wrds_ivydb_options.csv'
RAW_PRICES = 'market_data/wrds/options/wrds_ivydb_security_prices.csv'
RAW_SHORT = 'market_data/wrds/equity/wrds_short_interest_monthly.csv'
OUTPUT_DIR = 'market_data/wrds_compact'

os.makedirs(OUTPUT_DIR, exist_ok=True)

def process_wrds():
    con = duckdb.connect()
    
    print("1. Processing IvyDB Security Prices...")
    price_output = os.path.join(OUTPUT_DIR, 'wrds_ivydb_underlying_eod_prices.parquet')
    con.execute(f"""
        COPY (
            SELECT 
                secid, 
                date, 
                cusip,
                ticker,
                close, 
                volume, 
                "return" as ret_1d,
                shrout as shares_out
            FROM read_csv_auto('{RAW_PRICES}')
        ) TO '{price_output}' (FORMAT PARQUET)
    """)
    print(f"   Prices saved to {price_output}")

    print("2. Processing Short Interest...")
    short_output = os.path.join(OUTPUT_DIR, 'wrds_short_interest_monthly.parquet')
    con.execute(f"""
        COPY (
            SELECT 
                tic as ticker,
                datadate as date,
                gvkey,
                cik,
                shortint,
                shortintadj
            FROM read_csv_auto('{RAW_SHORT}')
        ) TO '{short_output}' (FORMAT PARQUET)
    """)
    print(f"   Short Interest saved to {short_output}")

    print("3. Processing IvyDB Options in Monthly Chunks...")
    # Get unique months from the file
    months = con.execute(f"SELECT DISTINCT strftime(date, '%Y-%m') as m FROM read_csv_auto('{RAW_OPTIONS}') ORDER BY m").df()['m'].tolist()
    
    for month in months:
        print(f"   Processing {month}...")
        month_output = os.path.join(OUTPUT_DIR, f'options_features_{month}.parquet')
        
        # Aggregation Logic:
        # We compute Greeks sums and IV stats at (secid, date) grain.
        # We also compute an IV Skew proxy (Put IV - Call IV)
        con.execute(f"""
            COPY (
                WITH daily_agg AS (
                    SELECT 
                        secid,
                        date,
                        ticker,
                        COUNT(*) as n_contracts,
                        COUNT(DISTINCT exdate) as n_expiries,
                        SUM(volume) as total_volume,
                        SUM(open_interest) as total_oi,
                        AVG(impl_volatility) as iv_mean,
                        PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY impl_volatility) as iv_median,
                        SUM(gamma) as gamma_sum,
                        SUM(delta) as delta_sum,
                        SUM(vega) as vega_sum,
                        SUM(ABS(gamma)) as gamma_abs_sum,
                        AVG(CASE WHEN cp_flag = 'P' THEN impl_volatility END) as iv_put_mean,
                        AVG(CASE WHEN cp_flag = 'C' THEN impl_volatility END) as iv_call_mean
                    FROM read_csv_auto('{RAW_OPTIONS}')
                    WHERE strftime(date, '%Y-%m') = '{month}'
                    GROUP BY secid, date, ticker
                )
                SELECT 
                    *,
                    (iv_put_mean - iv_call_mean) as iv_skew_proxy
                FROM daily_agg
            ) TO '{month_output}' (FORMAT PARQUET)
        """)
        
    print("All WRDS components processed successfully.")

if __name__ == "__main__":
    process_wrds()
