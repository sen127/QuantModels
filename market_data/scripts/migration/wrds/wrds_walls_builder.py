import duckdb
import os

# Paths
RAW_OPTIONS = 'market_data/wrds/options/wrds_ivydb_options.csv'
OUTPUT_DIR = 'market_data/wrds_compact'

os.makedirs(OUTPUT_DIR, exist_ok=True)

def build_walls():
    con = duckdb.connect()
    
    print("Processing WRDS Option Walls (Top 10 Strikes by OI) in Monthly Chunks...")
    # Get unique months from the file
    months = con.execute(f"SELECT DISTINCT strftime(date, '%Y-%m') as m FROM read_csv_auto('{RAW_OPTIONS}') ORDER BY m").df()['m'].tolist()
    
    for month in months:
        print(f"   Processing {month}...")
        month_output = os.path.join(OUTPUT_DIR, f'options_walls_{month}.parquet')
        
        con.execute(f"""
            COPY (
                WITH ranked_strikes AS (
                    SELECT 
                        secid,
                        date,
                        ticker,
                        cp_flag,
                        strike_price / 1000.0 as strike,
                        open_interest as oi,
                        volume,
                        impl_volatility as iv,
                        gamma,
                        ROW_NUMBER() OVER (
                            PARTITION BY secid, date, cp_flag 
                            ORDER BY open_interest DESC
                        ) as oi_rank
                    FROM read_csv_auto('{RAW_OPTIONS}')
                    WHERE strftime(date, '%Y-%m') = '{month}'
                      AND open_interest > 0
                )
                SELECT 
                    secid,
                    date,
                    ticker,
                    cp_flag,
                    strike,
                    oi,
                    volume,
                    iv,
                    gamma,
                    oi_rank
                FROM ranked_strikes
                WHERE oi_rank <= 10
            ) TO '{month_output}' (FORMAT PARQUET)
        """)
        
    print("Walls build complete.")

if __name__ == "__main__":
    build_walls()
