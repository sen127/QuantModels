import duckdb
import os

# Paths
RAW_OPTIONS = 'market_data/wrds/options/wrds_ivydb_options.csv'
RAW_PRICES = 'market_data/wrds/options/wrds_ivydb_security_prices.csv'
OUTPUT_DIR = 'market_data/wrds_compact'

os.makedirs(OUTPUT_DIR, exist_ok=True)

def build_surface():
    con = duckdb.connect()
    
    print("Loading Prices into memory for joining...")
    con.execute(f"CREATE VIEW v_prices AS SELECT secid, date, close FROM read_csv_auto('{RAW_PRICES}')")

    print("Processing Surface Buckets in Monthly Chunks...")
    # Get unique months from the file
    months = con.execute(f"SELECT DISTINCT strftime(date, '%Y-%m') as m FROM read_csv_auto('{RAW_OPTIONS}') ORDER BY m").df()['m'].tolist()
    
    for month in months:
        print(f"   Processing {month}...")
        month_output = os.path.join(OUTPUT_DIR, f'options_surface_{month}.parquet')
        
        con.execute(f"""
            COPY (
                WITH raw_data AS (
                    SELECT 
                        o.secid,
                        o.date,
                        o.exdate,
                        o.cp_flag,
                        o.strike_price / 1000.0 as strike,
                        p.close,
                        (o.strike_price / 1000.0) / NULLIF(p.close, 0) as moneyness,
                        date_diff('day', o.date, o.exdate) as dte,
                        o.impl_volatility as iv,
                        o.volume,
                        o.open_interest as oi,
                        o.gamma,
                        o.delta,
                        o.vega
                    FROM read_csv_auto('{RAW_OPTIONS}') o
                    JOIN v_prices p ON o.secid = p.secid AND o.date = p.date
                    WHERE strftime(o.date, '%Y-%m') = '{month}'
                ),
                bucketed AS (
                    SELECT 
                        *,
                        CASE 
                            WHEN moneyness < 0.8 THEN 'm1_dist_otm_p'
                            WHEN moneyness < 0.95 THEN 'm2_near_otm_p'
                            WHEN moneyness < 1.05 THEN 'm3_atm'
                            WHEN moneyness < 1.2 THEN 'm4_near_otm_c'
                            ELSE 'm5_dist_otm_c'
                        END as m_bucket,
                        CASE 
                            WHEN dte <= 7 THEN 't1_ultra_short'
                            WHEN dte <= 30 THEN 't2_monthly'
                            WHEN dte <= 90 THEN 't3_quarterly'
                            ELSE 't4_leaps'
                        END as t_bucket
                    FROM raw_data
                )
                SELECT 
                    secid,
                    date,
                    m_bucket,
                    t_bucket,
                    COUNT(*) as n_contracts,
                    SUM(volume) as vol_sum,
                    SUM(oi) as oi_sum,
                    AVG(iv) as iv_mean,
                    PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY iv) as iv_median,
                    SUM(gamma) as gamma_sum,
                    SUM(vega) as vega_sum,
                    SUM(delta) as delta_sum
                FROM bucketed
                GROUP BY secid, date, m_bucket, t_bucket
            ) TO '{month_output}' (FORMAT PARQUET)
        """)
        
    print("Surface build complete.")

if __name__ == "__main__":
    build_surface()
