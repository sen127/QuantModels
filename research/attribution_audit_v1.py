import pandas as pd
import numpy as np
from sklearn.ensemble import RandomForestRegressor
from scipy.stats import spearmanr
import os

def run_attribution_audit():
    file_path = 'research/training_set_v3_horizons.parquet'
    if not os.path.exists(file_path):
        print("Data not found.")
        return

    df = pd.read_parquet(file_path)
    df = df[df['is_sniper'] == True].sort_values('session_date')
    
    # Calculate 20-day ADV in $
    df['dollar_volume'] = df['volume'] * df['px_close_t']
    df['adv20'] = df.groupby('instrument_id')['dollar_volume'].transform(lambda x: x.rolling(20).mean())

    features = [
        'ret_1d', 'ret_5d', 'ret_20d', 'ret_63d', 'vol_20d',
        'wrds_skew', 'wrds_term_slope', 'wrds_gamma_conc', 'wrds_oi_conc', 'wrds_iv_atm_mean'
    ]
    label = 'label_1d'

    unique_dates = sorted(df['session_date'].unique())
    start_offset = 60
    
    results = []

    for i in range(start_offset, len(unique_dates), 5):
        train_dates = unique_dates[:i]
        test_dates = unique_dates[i:i+5]
        
        train_df = df[df['session_date'].isin(train_dates)].dropna(subset=[label])
        total_test_df = df[df['session_date'].isin(test_dates)].dropna(subset=[label])
        
        if len(train_df) < 100 or len(total_test_df) < 20:
            continue
            
        model = RandomForestRegressor(n_estimators=100, max_depth=4, random_state=42, n_jobs=-1)
        model.fit(train_df[features].fillna(0), train_df[label])
        
        for test_date in test_dates:
            day_df = total_test_df[total_test_df['session_date'] == test_date].copy()
            if len(day_df) < 20: continue
            
            day_df['score'] = model.predict(day_df[features].fillna(0))
            day_df['alpha_1d'] = -day_df['score']
            
            # Buckets
            buckets = {
                'Full': day_df,
                'Low ADV (<20M)': day_df[day_df['adv20'] < 20e6],
                'Mid ADV (20-50M)': day_df[(day_df['adv20'] >= 20e6) & (day_df['adv20'] < 50e6)],
                'High ADV (>50M)': day_df[day_df['adv20'] >= 50e6]
            }
            
            for b_name, b_df in buckets.items():
                if len(b_df) < 10: continue
                
                # IC (Flipped)
                ic, _ = spearmanr(b_df['alpha_1d'], b_df[label])
                
                # Mean Spread (Top 10 vs Bottom 10)
                b_df = b_df.sort_values('alpha_1d', ascending=False)
                n = min(10, len(b_df) // 2)
                spread = b_df.head(n)[label].mean() - b_df.tail(n)[label].mean()
                
                results.append({
                    'date': test_date,
                    'bucket': b_name,
                    'ic': ic,
                    'spread': spread,
                    'count': len(b_df)
                })

    audit_df = pd.DataFrame(results)
    summary = audit_df.groupby('bucket').agg({
        'ic': ['mean', lambda x: (x.mean() / (x.std() / np.sqrt(len(x))))],
        'spread': 'mean',
        'count': 'median'
    })
    summary.columns = ['Mean IC', 'IC T-Stat', 'Mean Spread (bps)', 'Median Names']
    summary['Mean Spread (bps)'] *= 10000
    
    print("\n--- UNIVERSE ATTRIBUTION AUDIT ---")
    print(summary)

    # Spot check for high ADV bucket sign
    high_adv = audit_df[audit_df['bucket'] == 'High ADV (>50M)']
    if not high_adv.empty:
        m_ic = high_adv['ic'].mean()
        t_stat = m_ic / (high_adv['ic'].std() / np.sqrt(len(high_adv)))
        print(f"\nHigh ADV Bucket Sign Check: Mean IC = {m_ic:.4f}, T-Stat = {t_stat:.2f}")

if __name__ == "__main__":
    run_attribution_audit()
