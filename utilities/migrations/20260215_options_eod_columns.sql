-- Migration to freeze options EOD schema
ALTER TABLE md_options_eod_daily ADD COLUMN IF NOT EXISTS net_gex DOUBLE;
ALTER TABLE md_options_eod_daily ADD COLUMN IF NOT EXISTS call_wall DOUBLE;
ALTER TABLE md_options_eod_daily ADD COLUMN IF NOT EXISTS put_wall DOUBLE;
ALTER TABLE md_options_eod_daily ADD COLUMN IF NOT EXISTS gamma_strength DOUBLE;
ALTER TABLE md_options_eod_daily ADD COLUMN IF NOT EXISTS iv_mean DOUBLE;
ALTER TABLE md_options_eod_daily ADD COLUMN IF NOT EXISTS vanna_index DOUBLE;
ALTER TABLE md_options_eod_daily ADD COLUMN IF NOT EXISTS dex_index DOUBLE;
ALTER TABLE md_options_eod_daily ADD COLUMN IF NOT EXISTS total_call_oi DOUBLE;
ALTER TABLE md_options_eod_daily ADD COLUMN IF NOT EXISTS total_put_oi DOUBLE;
ALTER TABLE md_options_eod_daily ADD COLUMN IF NOT EXISTS total_call_vol DOUBLE;
ALTER TABLE md_options_eod_daily ADD COLUMN IF NOT EXISTS total_put_vol DOUBLE;
ALTER TABLE md_options_eod_daily ADD COLUMN IF NOT EXISTS net_gamma_proxy DOUBLE;
