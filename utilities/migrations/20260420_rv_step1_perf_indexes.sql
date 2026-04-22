-- RV Step1 performance indexes
-- Safe to re-run (IF NOT EXISTS); uses CONCURRENTLY to avoid long write blocking.

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_ats_weekly_symbol_week_tier
ON public.ats_weekly USING btree (issuesymbolidentifier, week DESC, tier);

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_av_company_overview_symbol_asof_pulled
ON public.av_company_overview_daily USING btree (ticker, asof_date DESC, pulled_at DESC);

