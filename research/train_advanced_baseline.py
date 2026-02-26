import pandas as pd
import numpy as np
from sklearn.ensemble import RandomForestRegressor
from scipy.stats import spearmanr
import os

def run_flip_checks():
    file_path = 'research/training_set_v3_horizons.parquet'
    if not os.path.exists(file_path):
        print("Data not found.")
        return

    df = pd.read_parquet(file_path)
    # Focus on Sniper (Price Daily) for best signal quality
    df = df[df['is_sniper'] == True].sort_values('session_date')
    
    features = [
        'ret_1d', 'ret_5d', 'ret_20d', 'ret_63d', 'vol_20d',
        'wrds_skew', 'wrds_term_slope', 'wrds_gamma_conc', 'wrds_oi_conc', 'wrds_iv_atm_mean'
    ]
    label = 'label_1d'

    unique_dates = sorted(df['session_date'].unique())
    start_offset = min(60, len(unique_dates) // 2)
    
    results = {
        'ic_raw': [],
        'ic_flipped_score': [],
        'ic_flipped_label': [],
        'ic_rank': []
    }

    for i in range(start_offset, len(unique_dates), 5):
        train_dates = unique_dates[:i]
        test_dates = unique_dates[i:i+5]
        
        train_df = df[df['session_date'].isin(train_dates)].dropna(subset=[label])
        test_df = df[df['session_date'].isin(test_dates)].dropna(subset=[label])
        
        if len(train_df) < 100 or len(test_df) < 20:
            continue
            
        model = RandomForestRegressor(n_estimators=100, max_depth=4, random_state=42, n_jobs=-1)
        model.fit(train_df[features].fillna(0), train_df[label])
        
        test_df = test_df.copy()
        # 'score' is the predicted return from the model
        test_df['score'] = model.predict(test_df[features].fillna(0))
        
        for d in test_dates:
            date_df = test_df[test_df['session_date'] == d]
            if len(date_df) < 10: continue
            
            y = date_df[label]
            s = date_df['score']
            
            ic_raw, _ = spearmanr(s, y)
            ic_flip_s, _ = spearmanr(-s, y)
            ic_flip_y, _ = spearmanr(s, -y)
            ic_rank, _ = spearmanr(s.rank(), y)
            
            results['ic_raw'].append(ic_raw)
            results['ic_flipped_score'].append(ic_flip_s)
            results['ic_flipped_label'].append(ic_flip_y)
            results['ic_rank'].append(ic_rank)

    print("--- IC FLIP CHECKS (Sniper Universe | 1-Day) ---")
    for key, vals in results.items():
        m = np.mean(vals)
        t = m / (np.std(vals) / np.sqrt(len(vals)))
        print(f"{key:20}: Mean IC = {m:.4f} | T-Stat = {t:.2f}")

if __name__ == "__main__":
    run_flip_checks()
