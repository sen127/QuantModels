## Indexes


 schemaname |         tablename         |           indexname            |                                                                     indexdef                                                                     
------------+---------------------------+--------------------------------+--------------------------------------------------------------------------------------------------------------------------------------------------
 public     | av_ohlcv_daily            | av_ohlcv_daily_pkey            | CREATE UNIQUE INDEX av_ohlcv_daily_pkey ON public.av_ohlcv_daily USING btree (ticker, session_date)
 public     | av_ohlcv_intraday         | av_ohlcv_intraday_pkey         | CREATE UNIQUE INDEX av_ohlcv_intraday_pkey ON public.av_ohlcv_intraday USING btree (ticker, "interval", bar_ts)
 public     | av_ohlcv_intraday         | idx_av_intraday_ts             | CREATE INDEX idx_av_intraday_ts ON public.av_ohlcv_intraday USING btree (bar_ts)
 public     | av_ohlcv_ticker_status    | av_ohlcv_ticker_status_pkey    | CREATE UNIQUE INDEX av_ohlcv_ticker_status_pkey ON public.av_ohlcv_ticker_status USING btree (ticker)
 public     | av_options_chain_daily    | av_options_chain_daily_pkey    | CREATE UNIQUE INDEX av_options_chain_daily_pkey ON public.av_options_chain_daily USING btree (ticker, asof_date, contract_id)
 public     | av_options_chain_daily    | idx_av_options_ticker_asof     | CREATE INDEX idx_av_options_ticker_asof ON public.av_options_chain_daily USING btree (ticker, asof_date)
 public     | av_options_chain_snapshot | av_options_chain_snapshot_pkey | CREATE UNIQUE INDEX av_options_chain_snapshot_pkey ON public.av_options_chain_snapshot USING btree (ticker, asof_date, snapshot_ts, contract_id)
 public     | av_options_chain_snapshot | idx_av_opt_snap_ticker_date_ts | CREATE INDEX idx_av_opt_snap_ticker_date_ts ON public.av_options_chain_snapshot USING btree (ticker, asof_date, snapshot_ts)
 public     | av_options_ticker_status  | av_options_ticker_status_pkey  | CREATE UNIQUE INDEX av_options_ticker_status_pkey ON public.av_options_ticker_status USING btree (ticker)
 public     | factset_id_mapping        | factset_id_mapping_pkey        | CREATE UNIQUE INDEX factset_id_mapping_pkey ON public.factset_id_mapping USING btree (ticker)
 public     | security_master           | idx_security_master_tic        | CREATE INDEX idx_security_master_tic ON public.security_master USING btree (tic)
 public     | security_master           | security_master_pkey           | CREATE UNIQUE INDEX security_master_pkey ON public.security_master USING btree (instrument_id)
(12 rows)

----------------
 ats_weekly_pkey            | CREATE UNIQUE INDEX ats_weekly_pkey ON public.ats_weekly USING btree (tier, week, issuesymbolidentifier, mpid)
 idx_ats_weekly_week_symbol | CREATE INDEX idx_ats_weekly_week_symbol ON public.ats_weekly USING btree (week, issuesymbolidentifier)
(2 rows)




## Tables

### public.security_master

| column | type |
| --- | --- |
| instrument_id | bigint |
| tic | text |
| conm | text |
| conml | text |
| cusip | text |
| cik | text |
| gvkey | text |
| iid | text |
| exchg | text |
| secstat | text |
| costat | text |
| tpci | text |
| idbflag | text |
| stko | text |
| priusa | text |
| prican | text |
| prirow | text |
| add1 | text |
| add2 | text |
| add3 | text |
| add4 | text |
| addzip | text |
| city | text |
| state | text |
| county | text |
| incorp | text |
| loc | text |
| fic | text |
| busdesc | text |
| sic | text |
| naics | text |
| gsector | text |
| ggroup | text |
| gind | text |
| gsubind | text |
| spcindcd | text |
| spcseccd | text |
| spcsrc | text |
| ein | text |
| phone | text |
| fax | text |
| weburl | text |
| ipodate | date |
| fyrc | text |
| dldte | date |
| dlrsn | text |
| factset_fds_id | text |
| factset_entity_id | text |

### public.factset_id_mapping

| column | type |
| --- | --- |
| ticker | text |
| fds_id | text |
| entity_id | text |

### public.av_ohlcv_daily

| column | type |
| --- | --- |
| ticker | text |
| session_date | date |
| open | numeric |
| high | numeric |
| low | numeric |
| close | numeric |
| adj_close | numeric |
| volume | bigint |
| dividend_amount | numeric |
| split_coefficient | numeric |
| last_refreshed | date |
| output_size | text |
| time_zone | text |
| pulled_at | timestamp without time zone |

### public.av_ohlcv_ticker_status

| column | type |
| --- | --- |
| ticker | text |
| status | text |
| last_success | date |
| last_attempt | timestamp without time zone |
| last_error | text |
| updated_at | timestamp without time zone |

### public.av_ohlcv_intraday

| column | type |
| --- | --- |
| ticker | text |
| interval | text |
| bar_ts | timestamp without time zone |
| open | double precision |
| high | double precision |
| low | double precision |
| close | double precision |
| volume | bigint |
| last_refreshed | timestamp without time zone |
| pulled_at | timestamp without time zone |

### public.av_options_chain_daily

| column | type |
| --- | --- |
| ticker | text |
| asof_date | date |
| contract_id | text |
| expiration | date |
| strike | double precision |
| option_type | text |
| last_price | double precision |
| mark_price | double precision |
| bid_price | double precision |
| bid_size | bigint |
| ask_price | double precision |
| ask_size | bigint |
| volume | bigint |
| open_interest | bigint |
| implied_volatility | double precision |
| delta | double precision |
| gamma | double precision |
| theta | double precision |
| vega | double precision |
| rho | double precision |
| pulled_at | timestamp without time zone |

### public.av_options_ticker_status

| column | type |
| --- | --- |
| ticker | text |
| status | text |
| last_success | date |
| last_attempt | timestamp without time zone |
| last_error | text |
| updated_at | timestamp without time zone |

### public.av_options_chain_snapshot

| column | type |
| --- | --- |
| ticker | text |
| asof_date | date |
| snapshot_ts | timestamp without time zone |
| contract_id | text |
| expiration | date |
| strike | double precision |
| option_type | text |
| last_price | double precision |
| mark_price | double precision |
| bid_price | double precision |
| bid_size | bigint |
| ask_price | double precision |
| ask_size | bigint |
| volume | bigint |
| open_interest | bigint |
| implied_volatility | double precision |
| delta | double precision |
| gamma | double precision |
| theta | double precision |
| vega | double precision |
| rho | double precision |

### public.av_compaby_overview_daily
 Table "public.ats_weekly"
          Column          |            Type             | Collation | Nullable |      Default      
--------------------------+-----------------------------+-----------+----------+-------------------
 tier                     | text                        |           | not null | 
 week                     | date                        |           | not null | 
 tierdescription          | text                        |           |          | 
 issuesymbolidentifier    | text                        |           | not null | 
 issuename                | text                        |           |          | 
 marketparticipantname    | text                        |           |          | 
 mpid                     | text                        |           | not null | 
 totalweeklysharequantity | bigint                      |           |          | 
 totalweeklytradecount    | bigint                      |           |          | 
 lastupdatedate           | date                        |           |          | 
 source_file              | text                        |           | not null | 
 pulled_at                | timestamp without time zone |           | not null | CURRENT_TIMESTAMP
Indexes:
    "ats_weekly_pkey" PRIMARY KEY, btree (tier, week, issuesymbolidentifier, mpid)
    "idx_ats_weekly_week_symbol" btree (week, issuesymbolidentifier)





 pos |        column_name         |          data_type          | char_len | num_prec | num_scale | is_nullable |    col_default    
-----+----------------------------+-----------------------------+----------+----------+-----------+-------------+-------------------
   1 | ticker                     | text                        |          |          |           | NO          | 
   2 | asof_date                  | date                        |          |          |           | NO          | 
   3 | pulled_at                  | timestamp without time zone |          |          |           | NO          | CURRENT_TIMESTAMP
   4 | AssetType                  | text                        |          |          |           | YES         | 
   5 | CIK                        | text                        |          |          |           | YES         | 
   6 | Exchange                   | text                        |          |          |           | YES         | 
   7 | Currency                   | text                        |          |          |           | YES         | 
   8 | Country                    | text                        |          |          |           | YES         | 
   9 | Sector                     | text                        |          |          |           | YES         | 
  10 | Industry                   | text                        |          |          |           | YES         | 
  11 | FiscalYearEnd              | text                        |          |          |           | YES         | 
  12 | LatestQuarter              | date                        |          |          |           | YES         | 
  13 | MarketCapitalization       | bigint                      |          | 64       | 0         | YES         | 
  14 | EBITDA                     | bigint                      |          | 64       | 0         | YES         | 
  15 | PERatio                    | numeric                     |          |          |           | YES         | 
  16 | PEGRatio                   | numeric                     |          |          |           | YES         | 
  17 | BookValue                  | numeric                     |          |          |           | YES         | 
  18 | DividendPerShare           | numeric                     |          |          |           | YES         | 
  19 | DividendYield              | numeric                     |          |          |           | YES         | 
  20 | EPS                        | numeric                     |          |          |           | YES         | 
  21 | RevenuePerShareTTM         | numeric                     |          |          |           | YES         | 
  22 | ProfitMargin               | numeric                     |          |          |           | YES         | 
  23 | OperatingMarginTTM         | numeric                     |          |          |           | YES         | 
  24 | ReturnOnAssetsTTM          | numeric                     |          |          |           | YES         | 
  25 | ReturnOnEquityTTM          | numeric                     |          |          |           | YES         | 
  26 | RevenueTTM                 | bigint                      |          | 64       | 0         | YES         | 
  27 | GrossProfitTTM             | bigint                      |          | 64       | 0         | YES         | 
  28 | DilutedEPSTTM              | numeric                     |          |          |           | YES         | 
  29 | QuarterlyEarningsGrowthYOY | numeric                     |          |          |           | YES         | 
  30 | QuarterlyRevenueGrowthYOY  | numeric                     |          |          |           | YES         | 
  31 | AnalystTargetPrice         | numeric                     |          |          |           | YES         | 
  32 | AnalystRatingStrongBuy     | integer                     |          | 32       | 0         | YES         | 
  33 | AnalystRatingBuy           | integer                     |          | 32       | 0         | YES         | 
  34 | AnalystRatingHold          | integer                     |          | 32       | 0         | YES         | 
  35 | AnalystRatingSell          | integer                     |          | 32       | 0         | YES         | 
  36 | AnalystRatingStrongSell    | integer                     |          | 32       | 0         | YES         | 
  37 | TrailingPE                 | numeric                     |          |          |           | YES         | 
  38 | ForwardPE                  | numeric                     |          |          |           | YES         | 
  39 | PriceToSalesRatioTTM       | numeric                     |          |          |           | YES         | 
  40 | PriceToBookRatio           | numeric                     |          |          |           | YES         | 
  41 | EVToRevenue                | numeric                     |          |          |           | YES         | 
  42 | EVToEBITDA                 | numeric                     |          |          |           | YES         | 
  43 | Beta                       | numeric                     |          |          |           | YES         | 
  44 | 52WeekHigh                 | numeric                     |          |          |           | YES         | 
  45 | 52WeekLow                  | numeric                     |          |          |           | YES         | 
  46 | 50DayMovingAverage         | numeric                     |          |          |           | YES         | 
  47 | 200DayMovingAverage        | numeric                     |          |          |           | YES         | 
  48 | SharesOutstanding          | bigint                      |          | 64       | 0         | YES         | 
  49 | SharesFloat                | bigint                      |          | 64       | 0         | YES         | 
  50 | PercentInsiders            | numeric                     |          |          |           | YES         | 
  51 | PercentInstitutions        | numeric                     |          |          |           | YES         | 
  52 | DividendDate               | date                        |          |          |           | YES         | 
  53 | ExDividendDate             | date                        |          |          |           | YES         | 
(53 rows)

-[ RECORD 1 ]------------------------------------------------------------------------------------------------------------------------
indexname | av_company_overview_daily_pkey
indexdef  | CREATE UNIQUE INDEX av_company_overview_daily_pkey ON public.av_company_overview_daily USING btree (ticker, asof_date)
-[ RECORD 2 ]------------------------------------------------------------------------------------------------------------------------
indexname | idx_av_company_overview_symbol_date
indexdef  | CREATE INDEX idx_av_company_overview_symbol_date ON public.av_company_overview_daily USING btree (ticker, asof_date DESC)

