Step 01
python3 scripts/01_build_universe.py --fast

python3 scripts/01_build_universe.py --full


Step 02

python3 scripts/02_pull_daily_bars.py \
  --mode full \
  --history-days 730 \
  --warm-refresh-days 90 \
  --partial-refresh-days 90 \
  --threads 3 \
  --max-retries 2 \
  --universe data/processed/universe/universe_final.parquet

Step 3


