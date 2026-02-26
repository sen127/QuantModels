Step 0a
Nasdaq
python3 WhiteLotus/scripts/wl_00a_build_universe.py

Questrade
# QT_REFRESH_TOKEN is loaded from QuantModels/.env
python3 WhiteLotus/scripts/wl_00a_build_universe.py --validate-optionable questrade

Step 0b
weekend - to run with zero volume
python3 WhiteLotus/scripts/wl_00b_prefilter_universe.py \
  --date today \
  --mode universe \
  --near-pct 0.03 \
  --max-expiries 2 \
  --max-strikes-each-side 10 \
  --min-oi 3000 \
  --min-option-ids 20 \
  --min-side-oi 200 \
  --min-total-vol 50 \
  --allow-zero-vol \
  --one-sided-oi-mult 3 \
  --one-sided-vol-mult 3 \
  --top-n 200 \
  --flush-every 25 \
  --sleep 0.05

weekdays
python3 WhiteLotus/scripts/wl_00b_prefilter_universe.py \
  --date today \
  --mode universe \
  --near-pct 0.03 \
  --max-expiries 2 \
  --max-strikes-each-side 10 \
  --min-oi 3000 \
  --min-option-ids 20 \
  --min-side-oi 200 \
  --min-total-vol 50 \
  --one-sided-oi-mult 3 \
  --one-sided-vol-mult 3 \
  --top-n 200 \
  --flush-every 25 \
  --sleep 0.05


Step 00

Specify Date
python3 WhiteLotus/scripts/wl_00_download_options.py \
  --date 2026-01-16 \
  --use-candidates-latest \
  --max-expiries 8 \
  --pct-band 0.60 \
  --max-filters-per-post 20 \
  --sleep 0.25

python3 WhiteLotus/scripts/wl_00_download_options.py \
  --date today \
  --use-candidates-latest \
  --max-expiries 8 \
  --pct-band 0.60 \
  --max-filters-per-post 20 \
  --sleep 0.25

Step 01
python3 WhiteLotus/scripts/wl_01_options_scan.py --date 2026-01-18

Step 02
python3 WhiteLotus/scripts/wl_02_prices_for_candidates.py \
  --date 2026-01-18 \
  --min-dollar-volume 5000000 \
  --min-price 5 \
  --min-atr-pct 0.012 \
  --earnings-buffer-days 5

Step 03
python3 WhiteLotus/scripts/wl_03_cross_asset_pull.py --date today

Step 04
python3 WhiteLotus/scripts/wl_04_vol_structure.py \
  --date 2026-01-18 \
  --period 1y \
  --save-cache \
  --threads

Step 5
python3 WhiteLotus/scripts/wl_05_dark_vs_lit.py \
  --date 2026-01-18 --use-cache --period 1y --threads --save-cache \
  --flat-pct 0.40 \
  --acc-obv-top 0.80 --acc-adl-top 0.80 --acc-buy-top 0.60 --acc-force-top 0.60 \
  --dist-obv-bot 0.20 --dist-adl-bot 0.20 --dist-buy-bot 0.40 --dist-force-bot 0.40

  python3 WhiteLotus/scripts/wl_05_dark_vs_lit.py   --date 2026-01-18 --use-cache --period 1y --threads --save-cache   --auto-relax --min-acc 2 --min-dist 2

Step 6
python3 WhiteLotus/scripts/wl_06_score.py --date today
