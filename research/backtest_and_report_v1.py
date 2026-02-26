import pandas as pd
import numpy as np
from sklearn.ensemble import RandomForestRegressor
import os

def run_production_ready_backtest():
    file_path = 'research/training_set_v3_horizons.parquet'
    if not os.path.exists(file_path):
        print("Data not found.")
        return

    df = pd.read_parquet(file_path)
    df = df[df['is_sniper'] == True].sort_values('session_date')
    
    # ADV Filter: Mid-Bucket ($20M - $50M)
    df['dollar_volume'] = df['volume'] * df['px_close_t']
    df['adv20'] = df.groupby('instrument_id')['dollar_volume'].transform(lambda x: x.rolling(20).mean())
    df = df[(df['adv20'] >= 20e6) & (df['adv20'] <= 50e6)]

    features = [
        'ret_1d', 'ret_5d', 'ret_20d', 'ret_63d', 'vol_20d',
        'wrds_skew', 'wrds_term_slope', 'wrds_gamma_conc', 'wrds_oi_conc', 'wrds_iv_atm_mean'
    ]
    label = 'label_1d'

    unique_dates = sorted(df['session_date'].unique())
    start_offset = 60
    
    daily_stats = []
    current_portfolio = {'longs': set(), 'shorts': set()}
    
    # Execution Guardrails
    rank_buffer = 0.10 # Do not replace unless rank moves > 10%
    target_pct = 0.25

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
            test_df = total_test_df[total_test_df['session_date'] == test_date].copy()
            if len(test_df) < 20: continue
            
            # Prediction & Ranking
            test_df['alpha_1d'] = -model.predict(test_df[features].fillna(0))
            test_df = test_df.sort_values('alpha_1d', ascending=False)
            test_df['rank_pct'] = np.arange(len(test_df)) / (len(test_df) - 1)
            
            n_sel = max(1, int(len(test_df) * target_pct))
            
            # --- Buffer Logic ---
            # 1. Evaluate current holds
            keep_longs = set(test_df[(test_df['instrument_id'].isin(current_portfolio['longs'])) & 
                                     (test_df['rank_pct'] <= (target_pct + rank_buffer))]['instrument_id'])
            keep_shorts = set(test_df[(test_df['instrument_id'].isin(current_portfolio['shorts'])) & 
                                      (test_df['rank_pct'] >= (1.0 - target_pct - rank_buffer))]['instrument_id'])
            
            # 2. Add new candidates if below capacity
            new_long_pool = test_df[test_df['rank_pct'] <= target_pct]['instrument_id'].tolist()
            new_short_pool = test_df[test_df['rank_pct'] >= (1.0 - target_pct)]['instrument_id'].tolist()
            
            final_longs = list(keep_longs)
            for lid in new_long_pool:
                if len(final_longs) >= n_sel: break
                if lid not in final_longs: final_longs.append(lid)
                
            final_shorts = list(keep_shorts)
            for sid in new_short_pool:
                if len(final_shorts) >= n_sel: break
                if sid not in final_shorts: final_shorts.append(sid)
            
            current_portfolio['longs'] = set(final_longs)
            current_portfolio['shorts'] = set(final_shorts)

            # PnL & Stats
            longs_data = test_df[test_df['instrument_id'].isin(final_longs)]
            shorts_data = test_df[test_df['instrument_id'].isin(final_shorts)]
            
            if not longs_data.empty and not shorts_data.empty:
                spread = longs_data[label].mean() - shorts_data[label].mean()
                daily_stats.append({
                    'date': test_date,
                    'spread': spread,
                    'ids': set(final_longs + final_shorts)
                })

    stats_df = pd.DataFrame(daily_stats)
    
    # Turnover
    total_to = 0
    for j in range(1, len(stats_df)):
        prev = stats_df.iloc[j-1]['ids']
        curr = stats_df.iloc[j]['ids']
        if curr:
            change = 1.0 - (len(curr.intersection(prev)) / len(curr))
            total_to += change
    avg_turnover = total_to / (len(stats_df) - 1) if len(stats_df) > 1 else 0
    
    def calc_metrics(sdf, cost_bps=0):
        cost_frac = cost_bps / 10000.0
        net_ret = sdf['spread'] - (avg_turnover * 2 * cost_frac)
        m = net_ret.mean()
        v = net_ret.std()
        sh = (m / v) * np.sqrt(252) if v > 0 else 0
        return m * 10000, sh

    print("\n--- PHOENIX V1 PRODUCTION AUDIT (Breadth + Rank Buffer) ---")
    print(f"Avg Daily Turnover: {avg_turnover:.2%}")
    for bps in [0, 5, 10]:
        m, s = calc_metrics(stats_df, bps)
        print(f"{bps:>2} bps/side: Net Spread {m:>6.2f} bps | Sharpe {s:>5.2f}")

if __name__ == "__main__":
    run_production_ready_backtest()
