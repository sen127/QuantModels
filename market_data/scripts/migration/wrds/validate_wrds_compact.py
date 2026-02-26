import duckdb
import glob
import os
import pandas as pd

COMPACT_DIR = 'market_data/wrds_compact'

def run_tests():
    con = duckdb.connect()
    
    print("--- 1. Coverage Sanity ---")
    
    # Underlying Prices
    price_file = os.path.join(COMPACT_DIR, 'wrds_ivydb_underlying_eod_prices.parquet')
    price_stats = con.execute(f"""
        SELECT 
            MIN(date) as min_date, 
            MAX(date) as max_date, 
            COUNT(*) as row_count,
            COUNT(DISTINCT secid) as distinct_secids
        FROM '{price_file}'
    """).df()
    print("Underlying Prices Coverage:")
    print(price_stats)
    
    # Options Features (Aggregated)
    features_pattern = os.path.join(COMPACT_DIR, 'options_features_*.parquet')
    feature_stats = con.execute(f"""
        SELECT 
            MIN(date) as min_date, 
            MAX(date) as max_date, 
            COUNT(*) as row_count,
            COUNT(DISTINCT secid) as distinct_secids
        FROM '{features_pattern}'
    """).df()
    print("\nOptions Features Coverage:")
    print(feature_stats)

    # Options Surface
    surface_pattern = os.path.join(COMPACT_DIR, 'options_surface_*.parquet')
    surface_stats = con.execute(f"""
        SELECT 
            MIN(date) as min_date, 
            MAX(date) as max_date, 
            COUNT(*) as row_count
        FROM '{surface_pattern}'
    """).df()
    print("\nOptions Surface Coverage:")
    print(surface_stats)

    # Options Walls
    walls_pattern = os.path.join(COMPACT_DIR, 'options_walls_*.parquet')
    walls_stats = con.execute(f"""
        SELECT 
            MIN(date) as min_date, 
            MAX(date) as max_date, 
            COUNT(*) as row_count
        FROM '{walls_pattern}'
    """).df()
    print("\nOptions Walls Coverage:")
    print(walls_stats)

    print("\n--- 2. Key Uniqueness ---")
    
    # Key Uniqueness for Prices
    price_dupes = con.execute(f"""
        SELECT secid, date, COUNT(*) 
        FROM '{price_file}' 
        GROUP BY secid, date 
        HAVING COUNT(*) > 1
    """).fetchall()
    print(f"Underlying Prices Duplicates (secid, date): {len(price_dupes)}")

    # Key Uniqueness for Features
    feature_dupes = con.execute(f"""
        SELECT secid, date, COUNT(*) 
        FROM '{features_pattern}' 
        GROUP BY secid, date 
        HAVING COUNT(*) > 1
    """).fetchall()
    print(f"Options Features Duplicates (secid, date): {len(feature_dupes)}")

    # Key Uniqueness for Surface
    surface_dupes = con.execute(f"""
        SELECT secid, date, m_bucket, t_bucket, COUNT(*) 
        FROM '{surface_pattern}' 
        GROUP BY secid, date, m_bucket, t_bucket 
        HAVING COUNT(*) > 1
    """).fetchall()
    print(f"Options Surface Duplicates (secid, date, m_bucket, t_bucket): {len(surface_dupes)}")

    # Key Uniqueness for Walls
    walls_dupes = con.execute(f"""
        SELECT secid, date, cp_flag, oi_rank, COUNT(*) 
        FROM '{walls_pattern}' 
        GROUP BY secid, date, cp_flag, oi_rank 
        HAVING COUNT(*) > 1
    """).fetchall()
    print(f"Options Walls Duplicates (secid, date, cp_flag, oi_rank): {len(walls_dupes)}")

    print("\n--- 3. Join Integrity & Null Checks ---")
    
    # Join Integrity: Options Features -> Prices
    join_integrity = con.execute(f"""
        SELECT 
            COUNT(f.secid) as total_feature_rows,
            COUNT(p.secid) as matched_price_rows,
            (COUNT(p.secid) * 100.0 / COUNT(f.secid)) as match_pct
        FROM '{features_pattern}' f
        LEFT JOIN '{price_file}' p ON f.secid = p.secid AND f.date = p.date
    """).df()
    print("Join Integrity (Features -> Prices):")
    print(join_integrity)

    # Null Rate Checks for Features
    null_checks = con.execute(f"""
        SELECT 
            COUNT(*) as total_rows,
            SUM(CASE WHEN iv_mean IS NULL THEN 1 ELSE 0 END) * 100.0 / COUNT(*) as iv_null_pct,
            SUM(CASE WHEN gamma_sum IS NULL THEN 1 ELSE 0 END) * 100.0 / COUNT(*) as gamma_null_pct,
            SUM(CASE WHEN total_oi IS NULL THEN 1 ELSE 0 END) * 100.0 / COUNT(*) as oi_null_pct,
            SUM(CASE WHEN total_volume IS NULL THEN 1 ELSE 0 END) * 100.0 / COUNT(*) as vol_null_pct
        FROM '{features_pattern}'
    """).df()
    print("\nNull Rate Checks (Features):")
    print(null_checks)

if __name__ == "__main__":
    run_tests()
