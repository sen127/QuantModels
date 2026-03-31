from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any, Dict, Optional, Sequence

import pandas as pd

from utilities.data_access.fundamentals import get_latest_fundamentals
from utilities.data_policy import normalize_source_order
from utilities.postgres import postgres_available, query_postgres_df_readonly


_BAREMETAL_ROOT = Path(__file__).resolve().parents[2]
_FIN_CACHE_DIR = _BAREMETAL_ROOT / "data" / "cache" / "biotech" / "financials"


def _as_float(value: Any) -> Optional[float]:
    try:
        if value is None:
            return None
        txt = str(value).strip()
        if txt == "" or txt.lower() in {"none", "null", "nan", "na", "n/a", "-"}:
            return None
        return float(txt.replace(",", ""))
    except Exception:
        return None


def _to_date_str(value: Any) -> str:
    ts = pd.to_datetime(value, errors="coerce")
    if pd.isna(ts):
        return dt.date.today().isoformat()
    return ts.date().isoformat()


def _sum_quarters(reports: list[dict[str, Any]], keys: Sequence[str], n: int = 4) -> Optional[float]:
    vals: list[float] = []
    for row in reports[: max(0, int(n))]:
        if not isinstance(row, dict):
            continue
        v = None
        for key in keys:
            v = _as_float(row.get(key))
            if v is not None:
                break
        if v is not None:
            vals.append(float(v))
    if not vals:
        return None
    return float(sum(vals))


def _first_of(row: dict[str, Any], keys: Sequence[str]) -> Optional[float]:
    for key in keys:
        v = _as_float(row.get(key))
        if v is not None:
            return v
    return None


def _is_missing(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip() == ""
    try:
        return bool(pd.isna(value))
    except Exception:
        return False


def _cache_path(ticker: str) -> Path:
    t = str(ticker or "").strip().upper()
    _FIN_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    return _FIN_CACHE_DIR / f"{t}.json"


def _load_cache(ticker: str, asof_date: str, max_age_days: int = 3) -> dict[str, Any]:
    p = _cache_path(ticker)
    if not p.exists():
        return {}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return {}
        cache_asof = str(raw.get("asof_date") or "")
        if cache_asof and cache_asof <= str(asof_date):
            return raw
        mtime = dt.datetime.fromtimestamp(p.stat().st_mtime)
        if (dt.datetime.utcnow() - mtime).days <= max_age_days:
            return raw
    except Exception:
        return {}
    return {}


def _write_cache(ticker: str, payload: dict[str, Any]) -> None:
    p = _cache_path(ticker)
    tmp = p.with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps(payload, default=str), encoding="utf-8")
        tmp.replace(p)
    except Exception:
        return


def _db_latest_overview(ticker: str, asof_date: str) -> dict[str, Any]:
    if not postgres_available():
        return {}

    t = str(ticker or "").strip().upper()
    attempts = [
        """
        SELECT
          UPPER(ticker) AS ticker,
          asof_date,
          pulled_at,
          "Name"::text AS company_name,
          "Sector"::text AS sector,
          "Industry"::text AS industry,
          NULLIF(TRIM("CIK"), '')::text AS cik,
          "MarketCapitalization"::double precision AS market_cap,
          "SharesOutstanding"::double precision AS shares_outstanding,
          "SharesFloat"::double precision AS shares_float,
          "Beta"::double precision AS beta,
          "AnalystTargetPrice"::double precision AS analyst_target_price,
          "RevenueTTM"::double precision AS revenue_ttm,
          "GrossProfitTTM"::double precision AS gross_profit_ttm
        FROM public.av_company_overview_daily
        WHERE UPPER(ticker) = %s
          AND asof_date <= %s::date
        ORDER BY asof_date DESC, pulled_at DESC NULLS LAST
        LIMIT 1
        """,
        """
        SELECT
          UPPER(ticker) AS ticker,
          asof_date,
          pulled_at,
          "Sector"::text AS sector,
          "Industry"::text AS industry,
          NULLIF(TRIM("CIK"), '')::text AS cik,
          "MarketCapitalization"::double precision AS market_cap,
          "Beta"::double precision AS beta,
          "RevenueTTM"::double precision AS revenue_ttm,
          "GrossProfitTTM"::double precision AS gross_profit_ttm
        FROM public.av_company_overview_daily
        WHERE UPPER(ticker) = %s
          AND asof_date <= %s::date
        ORDER BY asof_date DESC, pulled_at DESC NULLS LAST
        LIMIT 1
        """,
    ]

    for q in attempts:
        try:
            df = query_postgres_df_readonly(q, [t, str(asof_date)])
        except Exception:
            continue
        if df is None or df.empty:
            continue
        return {k: v for k, v in df.iloc[0].to_dict().items()}
    return {}


def _db_latest_close(ticker: str, asof_date: str) -> Optional[float]:
    if not postgres_available():
        return None
    q = """
    SELECT close::double precision AS close
    FROM public.av_ohlcv_daily
    WHERE UPPER(ticker) = %s
      AND session_date <= %s::date
    ORDER BY session_date DESC
    LIMIT 1
    """
    try:
        df = query_postgres_df_readonly(q, [str(ticker or "").strip().upper(), str(asof_date)])
    except Exception:
        return None
    if df is None or df.empty:
        return None
    return _as_float(df.iloc[0].get("close"))


def _extract_av_snapshot(av_client: Any, ticker: str) -> dict[str, Any]:
    ov = av_client.overview(ticker)
    quote = av_client.global_quote(ticker)
    inc = av_client.income_statement(ticker)
    bs = av_client.balance_sheet(ticker)
    cf = av_client.cash_flow(ticker)
    earn = av_client.earnings(ticker)

    annual_inc = inc.get("annualReports", []) if isinstance(inc, dict) else []
    quarterly_inc = inc.get("quarterlyReports", []) if isinstance(inc, dict) else []
    annual_bs = bs.get("annualReports", []) if isinstance(bs, dict) else []
    quarterly_bs = bs.get("quarterlyReports", []) if isinstance(bs, dict) else []
    annual_cf = cf.get("annualReports", []) if isinstance(cf, dict) else []
    quarterly_cf = cf.get("quarterlyReports", []) if isinstance(cf, dict) else []

    la_inc = annual_inc[0] if annual_inc else {}
    la_bs = annual_bs[0] if annual_bs else {}
    lq_bs = quarterly_bs[0] if quarterly_bs else {}
    la_cf = annual_cf[0] if annual_cf else {}
    pa_inc = annual_inc[1] if len(annual_inc) > 1 else {}

    price = _as_float(quote.get("05. price")) if isinstance(quote, dict) else None
    if price is None:
        price = _as_float(quote.get("08. previous close")) if isinstance(quote, dict) else None
    if price is None:
        price = _as_float(ov.get("AnalystTargetPrice")) if isinstance(ov, dict) else None

    revenue_ttm = _sum_quarters(quarterly_inc, ["totalRevenue", "revenue"], n=4)
    if revenue_ttm is None:
        revenue_ttm = _as_float(la_inc.get("totalRevenue"))
    revenue_annual = _as_float(la_inc.get("totalRevenue"))
    revenue_annual_prev = _as_float(pa_inc.get("totalRevenue"))

    revenue_yoy_pct = None
    if revenue_annual is not None and revenue_annual_prev not in (None, 0):
        try:
            revenue_yoy_pct = ((revenue_annual - revenue_annual_prev) / abs(revenue_annual_prev)) * 100.0
        except Exception:
            revenue_yoy_pct = None

    gross_profit_ttm = _sum_quarters(quarterly_inc, ["grossProfit"], n=4)
    if gross_profit_ttm is None:
        gross_profit_ttm = _as_float(la_inc.get("grossProfit"))

    gross_margin_pct = None
    if revenue_ttm not in (None, 0) and gross_profit_ttm is not None:
        gross_margin_pct = (gross_profit_ttm / revenue_ttm) * 100.0

    rd_ttm = _sum_quarters(
        quarterly_inc,
        ["researchAndDevelopment", "researchAndDevelopmentExpense"],
        n=4,
    )
    if rd_ttm is None:
        rd_ttm = _first_of(la_inc, ["researchAndDevelopment", "researchAndDevelopmentExpense"])

    sga_ttm = _sum_quarters(quarterly_inc, ["sellingGeneralAndAdministrative"], n=4)
    if sga_ttm is None:
        sga_ttm = _as_float(la_inc.get("sellingGeneralAndAdministrative"))

    ebit_ttm = _sum_quarters(quarterly_inc, ["operatingIncome"], n=4)
    if ebit_ttm is None:
        ebit_ttm = _as_float(la_inc.get("operatingIncome"))

    ni_ttm = _sum_quarters(quarterly_inc, ["netIncome"], n=4)
    if ni_ttm is None:
        ni_ttm = _as_float(la_inc.get("netIncome"))

    op_cf_ttm = _sum_quarters(quarterly_cf, ["operatingCashflow"], n=4)
    if op_cf_ttm is None:
        op_cf_ttm = _as_float(la_cf.get("operatingCashflow"))

    capex_ttm = _sum_quarters(quarterly_cf, ["capitalExpenditures"], n=4)
    if capex_ttm is None:
        capex_ttm = _as_float(la_cf.get("capitalExpenditures"))

    fcf_ttm = None
    if op_cf_ttm is not None and capex_ttm is not None:
        fcf_ttm = op_cf_ttm - abs(capex_ttm)

    cash = _first_of(
        lq_bs,
        [
            "cashAndShortTermInvestments",
            "cashAndCashEquivalentsAtCarryingValue",
            "cashAndCashEquivalents",
        ],
    )
    if cash is None:
        cash = _first_of(
            la_bs,
            [
                "cashAndShortTermInvestments",
                "cashAndCashEquivalentsAtCarryingValue",
                "cashAndCashEquivalents",
            ],
        )

    short_term_investments = _first_of(lq_bs, ["shortTermInvestments"]) or _first_of(la_bs, ["shortTermInvestments"])

    total_debt = _first_of(
        lq_bs,
        [
            "shortLongTermDebtTotal",
            "longTermDebtNoncurrent",
            "currentDebt",
            "shortTermDebt",
        ],
    )
    if total_debt is None:
        total_debt = _first_of(
            la_bs,
            [
                "shortLongTermDebtTotal",
                "longTermDebtNoncurrent",
                "currentDebt",
                "shortTermDebt",
            ],
        )

    revenue_quarterly: list[dict[str, Any]] = []
    for row in quarterly_inc[:8]:
        if not isinstance(row, dict):
            continue
        period = str(row.get("fiscalDateEnding") or "")
        rev = _as_float(row.get("totalRevenue") or row.get("revenue"))
        gp = _as_float(row.get("grossProfit"))
        ni = _as_float(row.get("netIncome"))
        if period and rev is not None:
            revenue_quarterly.append(
                {
                    "period": period,
                    "revenue": rev,
                    "gross_profit": gp,
                    "net_income": ni,
                }
            )
    revenue_quarterly = sorted(revenue_quarterly, key=lambda x: str(x.get("period") or ""))

    next_earnings_date = None
    if isinstance(earn, dict):
        q_earn = earn.get("quarterlyEarnings", [])
        for row in q_earn if isinstance(q_earn, list) else []:
            if not isinstance(row, dict):
                continue
            rep_date = row.get("reportedDate")
            if rep_date:
                ts = pd.to_datetime(rep_date, errors="coerce")
                if not pd.isna(ts):
                    if ts.date() >= dt.date.today():
                        next_earnings_date = ts.date().isoformat()
                        break

    return {
        "company": {
            "name": str(ov.get("Name") or "").strip(),
            "sector": str(ov.get("Sector") or "").strip(),
            "industry": str(ov.get("Industry") or "").strip(),
            "cik": str(ov.get("CIK") or "").strip(),
            "description": str(ov.get("Description") or "").strip(),
            "website": str(ov.get("OfficialSite") or "").strip(),
            "exchange": str(ov.get("Exchange") or "").strip(),
        },
        "market": {
            "price": price,
            "market_cap": _as_float(ov.get("MarketCapitalization")),
            "shares_outstanding": _as_float(ov.get("SharesOutstanding")),
            "shares_float": _as_float(ov.get("SharesFloat")),
            "beta": _as_float(ov.get("Beta")),
            "analyst_target_price": _as_float(ov.get("AnalystTargetPrice")),
            "change_pct": _as_float(quote.get("10. change percent").replace("%", "")) if isinstance(quote, dict) and quote.get("10. change percent") else None,
            "wk52_hi": _as_float(ov.get("52WeekHigh")),
            "wk52_lo": _as_float(ov.get("52WeekLow")),
            "ma_50d": _as_float(ov.get("50DayMovingAverage")),
            "ma_200d": _as_float(ov.get("200DayMovingAverage")),
        },
        "financials": {
            "cash": cash,
            "short_term_investments": short_term_investments,
            "total_debt": total_debt,
            "revenue_ttm": revenue_ttm,
            "revenue_annual": revenue_annual,
            "revenue_yoy_pct": revenue_yoy_pct,
            "revenue_quarterly": revenue_quarterly,
            "gross_profit_ttm": gross_profit_ttm,
            "gross_margin_pct": gross_margin_pct,
            "rd_ttm": rd_ttm,
            "sga_ttm": sga_ttm,
            "ebit_ttm": ebit_ttm,
            "ni_ttm": ni_ttm,
            "op_cf_ttm": op_cf_ttm,
            "capex_ttm": capex_ttm,
            "fcf_ttm": fcf_ttm,
            "next_earnings_date": next_earnings_date,
        },
    }


def _extract_sec_snapshot(sec_client: Any, cik: Optional[str]) -> dict[str, Any]:
    c = str(cik or "").strip()
    if not c:
        return {}

    facts = sec_client.get_company_facts(c)
    if not facts:
        return {}

    cash, cash_ts, cash_tag = sec_client.extract_latest_fact(
        facts,
        tags=[
            "CashAndCashEquivalentsAtCarryingValue",
            "CashAndCashEquivalentsAndShortTermInvestments",
            "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
        ],
    )
    debt_lt, _, _ = sec_client.extract_latest_fact(
        facts,
        tags=["LongTermDebtNoncurrent", "LongTermDebt"],
    )
    debt_curr, _, _ = sec_client.extract_latest_fact(
        facts,
        tags=["DebtCurrent", "ShortTermBorrowings"],
    )
    revenue, rev_ts, rev_tag = sec_client.extract_latest_fact(
        facts,
        tags=["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax"],
    )
    gross_profit, _, _ = sec_client.extract_latest_fact(
        facts,
        tags=["GrossProfit"],
    )
    rd, _, _ = sec_client.extract_latest_fact(
        facts,
        tags=["ResearchAndDevelopmentExpense"],
    )
    op_cf, _, _ = sec_client.extract_latest_fact(
        facts,
        tags=["NetCashProvidedByUsedInOperatingActivities"],
    )
    capex, _, _ = sec_client.extract_latest_fact(
        facts,
        tags=["PaymentsToAcquirePropertyPlantAndEquipment"],
    )
    shares, _, _ = sec_client.extract_latest_fact(
        facts,
        tags=["CommonStockSharesOutstanding", "EntityCommonStockSharesOutstanding"],
        preferred_units=("shares",),
    )

    total_debt = None
    if debt_lt is not None or debt_curr is not None:
        total_debt = float((debt_lt or 0.0) + (debt_curr or 0.0))

    fcf = None
    if op_cf is not None and capex is not None:
        fcf = op_cf - abs(capex)

    return {
        "cash": cash,
        "total_debt": total_debt,
        "revenue_ttm": revenue,
        "gross_profit_ttm": gross_profit,
        "rd_ttm": rd,
        "op_cf_ttm": op_cf,
        "capex_ttm": capex,
        "fcf_ttm": fcf,
        "shares_outstanding": shares,
        "source_detail": {
            "cash": f"sec:{cash_tag or 'unknown'}@{cash_ts or 'na'}" if cash is not None else "",
            "revenue_ttm": f"sec:{rev_tag or 'unknown'}@{rev_ts or 'na'}" if revenue is not None else "",
        },
    }


def _set_if_present(target: Dict[str, Any], key: str, value: Any, *, overwrite: bool = False) -> bool:
    if _is_missing(value):
        return False
    if not overwrite and not _is_missing(target.get(key)):
        return False
    target[key] = value
    return True


def collect_financials(
    av_client: Any,
    sec_client: Any,
    ticker: str,
    *,
    asof_date: Optional[str] = None,
    source_order: Sequence[str] | str = ("cache", "db", "vendor"),
    force_refresh: bool = False,
) -> dict[str, Any]:
    symbol = str(ticker or "").strip().upper()
    asof = _to_date_str(asof_date)
    order = normalize_source_order(source_order)

    cached = _load_cache(symbol, asof) if "cache" in order else {}

    company: Dict[str, Any] = dict(cached.get("company") or {})
    market: Dict[str, Any] = dict(cached.get("market") or {})
    financials: Dict[str, Any] = dict(cached.get("financials") or {})
    source_audit: Dict[str, str] = dict(cached.get("source_audit") or {})

    if "db" in order:
        db_row = _db_latest_overview(symbol, asof)
        if db_row:
            if _set_if_present(company, "name", str(db_row.get("company_name") or "").strip()):
                source_audit["company.name"] = "db.av_company_overview_daily"
            if _set_if_present(company, "sector", str(db_row.get("sector") or "").strip()):
                source_audit["company.sector"] = "db.av_company_overview_daily"
            if _set_if_present(company, "industry", str(db_row.get("industry") or "").strip()):
                source_audit["company.industry"] = "db.av_company_overview_daily"
            if _set_if_present(company, "cik", str(db_row.get("cik") or "").strip()):
                source_audit["company.cik"] = "db.av_company_overview_daily"

            for k in ["market_cap", "shares_outstanding", "shares_float", "beta", "analyst_target_price"]:
                if _set_if_present(market, k, _as_float(db_row.get(k))):
                    source_audit[f"market.{k}"] = "db.av_company_overview_daily"

            for k in ["revenue_ttm", "gross_profit_ttm"]:
                if _set_if_present(financials, k, _as_float(db_row.get(k))):
                    source_audit[f"financials.{k}"] = "db.av_company_overview_daily"

        db_close = _db_latest_close(symbol, asof)
        if _set_if_present(market, "price", db_close):
            source_audit["market.price"] = "db.av_ohlcv_daily"

        # Shared DB-read accessor used in HoneyDew pattern.
        fund = get_latest_fundamentals([symbol], asof_date=asof)
        if fund is not None and not fund.empty:
            row = fund.iloc[0].to_dict()
            if _set_if_present(market, "market_cap", _as_float(row.get("market_cap"))):
                source_audit["market.market_cap"] = "db_fallback.get_latest_fundamentals"
            if _set_if_present(market, "shares_float", _as_float(row.get("float_shares"))):
                source_audit["market.shares_float"] = "db_fallback.get_latest_fundamentals"
            if _set_if_present(market, "beta", _as_float(row.get("beta"))):
                source_audit["market.beta"] = "db_fallback.get_latest_fundamentals"

    critical = [
        (financials, "cash"),
        (financials, "total_debt"),
        (financials, "revenue_ttm"),
        (market, "shares_outstanding"),
        (market, "price"),
    ]
    vendor_needed = force_refresh or any(_as_float(obj.get(k)) is None for obj, k in critical)

    if "vendor" in order and vendor_needed:
        av = _extract_av_snapshot(av_client, symbol)
        av_company = av.get("company", {})
        av_market = av.get("market", {})
        av_fin = av.get("financials", {})

        if _set_if_present(company, "name", str(av_company.get("name") or "").strip(), overwrite=force_refresh):
            source_audit["company.name"] = "vendor.alphavantage.overview"
        if _set_if_present(company, "sector", str(av_company.get("sector") or "").strip(), overwrite=force_refresh):
            source_audit["company.sector"] = "vendor.alphavantage.overview"
        if _set_if_present(company, "industry", str(av_company.get("industry") or "").strip(), overwrite=force_refresh):
            source_audit["company.industry"] = "vendor.alphavantage.overview"
        if _set_if_present(company, "cik", str(av_company.get("cik") or "").strip(), overwrite=force_refresh):
            source_audit["company.cik"] = "vendor.alphavantage.overview"
        if _set_if_present(company, "description", str(av_company.get("description") or "").strip(), overwrite=force_refresh):
            source_audit["company.description"] = "vendor.alphavantage.overview"
        if _set_if_present(company, "website", str(av_company.get("website") or "").strip(), overwrite=force_refresh):
            source_audit["company.website"] = "vendor.alphavantage.overview"
        if _set_if_present(company, "exchange", str(av_company.get("exchange") or "").strip(), overwrite=force_refresh):
            source_audit["company.exchange"] = "vendor.alphavantage.overview"

        for k in [
            "price",
            "market_cap",
            "shares_outstanding",
            "shares_float",
            "beta",
            "analyst_target_price",
            "change_pct",
            "wk52_hi",
            "wk52_lo",
            "ma_50d",
            "ma_200d",
        ]:
            if _set_if_present(market, k, _as_float(av_market.get(k)), overwrite=force_refresh):
                source_audit[f"market.{k}"] = "vendor.alphavantage"

        for k in [
            "cash",
            "short_term_investments",
            "total_debt",
            "revenue_ttm",
            "revenue_annual",
            "revenue_yoy_pct",
            "gross_profit_ttm",
            "gross_margin_pct",
            "rd_ttm",
            "sga_ttm",
            "ebit_ttm",
            "ni_ttm",
            "op_cf_ttm",
            "capex_ttm",
            "fcf_ttm",
        ]:
            if _set_if_present(financials, k, _as_float(av_fin.get(k)), overwrite=force_refresh):
                source_audit[f"financials.{k}"] = "vendor.alphavantage"
        if _set_if_present(financials, "next_earnings_date", av_fin.get("next_earnings_date"), overwrite=force_refresh):
            source_audit["financials.next_earnings_date"] = "vendor.alphavantage"
        if _set_if_present(financials, "revenue_quarterly", av_fin.get("revenue_quarterly"), overwrite=force_refresh):
            source_audit["financials.revenue_quarterly"] = "vendor.alphavantage"

        cik = str(company.get("cik") or sec_client.get_cik(symbol) or "").strip()
        if _set_if_present(company, "cik", cik):
            source_audit["company.cik"] = "vendor.sec.ticker_map"

        sec = _extract_sec_snapshot(sec_client, cik)
        for k in [
            "cash",
            "total_debt",
            "revenue_ttm",
            "gross_profit_ttm",
            "rd_ttm",
            "op_cf_ttm",
            "capex_ttm",
            "fcf_ttm",
            "shares_outstanding",
        ]:
            if _set_if_present(
                financials if k not in {"shares_outstanding"} else market,
                k,
                _as_float(sec.get(k)),
                overwrite=True,
            ):
                source_audit[f"{'market' if k == 'shares_outstanding' else 'financials'}.{k}"] = "vendor.sec.companyfacts"

    # Derived metrics
    cash = _as_float(financials.get("cash"))
    sti = _as_float(financials.get("short_term_investments"))
    cash_and_sti = cash if cash is not None else None
    if cash_and_sti is None and sti is not None:
        cash_and_sti = sti

    total_debt = _as_float(financials.get("total_debt")) or 0.0
    market_cap = _as_float(market.get("market_cap"))
    op_cf_ttm = _as_float(financials.get("op_cf_ttm"))
    revenue_ttm = _as_float(financials.get("revenue_ttm"))
    revenue_annual = _as_float(financials.get("revenue_annual"))
    if revenue_annual is None:
        revenue_annual = revenue_ttm

    quarterly_burn = None
    if op_cf_ttm is not None and op_cf_ttm < 0:
        quarterly_burn = abs(op_cf_ttm) / 4.0
    elif op_cf_ttm is not None and op_cf_ttm >= 0 and (revenue_ttm or 0.0) < 10_000_000:
        quarterly_burn = 0.0

    runway_quarters = None
    if cash_and_sti is not None and quarterly_burn is not None and quarterly_burn > 0:
        runway_quarters = cash_and_sti / quarterly_burn

    net_cash = None
    if cash_and_sti is not None:
        net_cash = cash_and_sti - (total_debt or 0.0)

    enterprise_value = None
    if market_cap is not None and cash_and_sti is not None:
        enterprise_value = market_cap + (total_debt or 0.0) - cash_and_sti

    financials["cash"] = cash_and_sti
    financials["total_debt"] = total_debt
    financials["revenue_ttm"] = revenue_ttm
    financials["revenue_annual"] = revenue_annual
    financials["quarterly_burn"] = quarterly_burn
    financials["avg_quarterly_burn"] = quarterly_burn
    financials["runway_quarters"] = runway_quarters
    financials["net_cash"] = net_cash
    financials["enterprise_value"] = enterprise_value
    financials["shares_outstanding"] = _as_float(market.get("shares_outstanding"))
    if financials.get("shares_outstanding") in (None, 0):
        financials["shares_outstanding"] = _as_float(market.get("shares_float"))
    financials["price"] = _as_float(market.get("price"))
    if financials.get("cash") not in (None, 0) and financials.get("shares_outstanding") not in (None, 0):
        financials["cash_per_share"] = financials["cash"] / financials["shares_outstanding"]
    if enterprise_value is not None and revenue_ttm not in (None, 0):
        financials["ev_rev_computed"] = enterprise_value / revenue_ttm
    if revenue_ttm not in (None, 0) and financials.get("gross_profit_ttm") is not None and _is_missing(financials.get("gross_margin_pct")):
        financials["gross_margin_pct"] = (financials["gross_profit_ttm"] / revenue_ttm) * 100.0
    financials["asof_date"] = asof

    market["ticker"] = symbol
    market["asof_date"] = asof
    market.setdefault("market_cap", _as_float(market.get("market_cap")))
    market.setdefault("analyst_target", _as_float(market.get("analyst_target_price")))
    market.setdefault("beta", _as_float(market.get("beta")))
    company.setdefault("name", symbol)
    company.setdefault("sector", "")
    company.setdefault("industry", "")
    company.setdefault("cik", "")
    company.setdefault("description", "")
    company.setdefault("website", "")
    company.setdefault("exchange", "")

    out = {
        "ticker": symbol,
        "asof_date": asof,
        "company": company,
        "market": market,
        "financials": financials,
        "source_audit": source_audit,
    }

    if "cache" in order or "vendor" in order:
        _write_cache(symbol, out)

    return out
