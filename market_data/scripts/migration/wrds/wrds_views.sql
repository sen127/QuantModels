-- WRDS Integration Views

CREATE OR REPLACE VIEW vw_wrds_prices AS
SELECT * FROM read_parquet('market_data/wrds_compact/wrds_ivydb_underlying_eod_prices.parquet');

CREATE OR REPLACE VIEW vw_wrds_options_features AS
SELECT * FROM read_parquet('market_data/wrds_compact/options_features_*.parquet');

CREATE OR REPLACE VIEW vw_wrds_options_surface AS
SELECT * FROM read_parquet('market_data/wrds_compact/options_surface_*.parquet');

CREATE OR REPLACE VIEW vw_wrds_options_walls AS
SELECT * FROM read_parquet('market_data/wrds_compact/options_walls_*.parquet');

CREATE OR REPLACE VIEW vw_wrds_short_interest AS
SELECT * FROM read_parquet('market_data/wrds_compact/wrds_short_interest_monthly.parquet');
