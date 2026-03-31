#!/usr/bin/env python3
"""BareMetal biotech orchestrator with HoneyDew-style source-order behavior.

Design goals
- Keep `cache -> db -> vendor` acquisition order configurable.
- Keep artifacts minimal but production-usable:
  - latest JSON output per ticker
  - append-only history CSV
  - append-only tape parquet (with CSV fallback)
- Preserve compatibility with existing report_generator JSON shape.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List

import pandas as pd


REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from biotech.api_clients import AlphaVantageClient, ClinicalTrialsClient, OpenFDAClient, SECClient
from biotech.data_financials import collect_financials
from biotech.data_regulatory import collect_regulatory
from biotech.data_risks_catalysts import extract_catalysts, generate_risk_factors
from biotech.data_trials import collect_trials
from biotech.schemas import Asset, AssetAssumptions, CompanyInfo, Financials, MasterOutput
from biotech.valuation_assets import evaluate_asset
from biotech.valuation_company import determine_class, determine_wacc, evaluate_company, load_config

try:
    from utilities.env_loader import load_env
except Exception:  # pragma: no cover
    load_env = None


SCRIPT_VERSION = "4.0.0"
ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT_DIR = ROOT / "data" / "outputs"
DEFAULT_HISTORY_CSV = ROOT / "data" / "history" / "biotech_run_history.csv"
DEFAULT_TAPE_PARQUET = ROOT / "data" / "tape" / "biotech_runs.parquet"
DEFAULT_AV_CACHE_DIR = ROOT / "data" / "cache" / "biotech" / "av_raw"


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return float(default)
        txt = str(value).strip()
        if txt == "" or txt.lower() in {"none", "nan", "null", "na", "n/a"}:
            return float(default)
        return float(txt)
    except Exception:
        return float(default)


def _atomic_write_json(payload: Dict[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    tmp.replace(path)


def _append_history_csv(path: Path, row: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    add = pd.DataFrame([row])
    if path.exists():
        try:
            old = pd.read_csv(path)
            merged = pd.concat([old, add], ignore_index=True)
        except Exception:
            merged = add
    else:
        merged = add
    merged.to_csv(path, index=False)


def _append_tape_parquet(path: Path, row: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    add = pd.DataFrame([row])

    if path.exists():
        try:
            old = pd.read_parquet(path)
            merged = pd.concat([old, add], ignore_index=True)
        except Exception:
            merged = add
    else:
        merged = add

    merged = merged.drop_duplicates(subset=["run_ts", "ticker"], keep="last")
    try:
        merged.to_parquet(path, index=False)
    except Exception:
        # Keep behavior resilient when parquet engine is unavailable.
        csv_fallback = path.with_suffix(".csv")
        merged.to_csv(csv_fallback, index=False)


def _flatten_asset_aliases(trials_bundle: Dict[str, Any]) -> List[str]:
    out: List[str] = []
    seen: set[str] = set()
    for a in trials_bundle.get("assets", []):
        for alias in a.get("asset_aliases", []):
            s = str(alias or "").strip()
            if not s:
                continue
            k = s.lower()
            if k in seen:
                continue
            seen.add(k)
            out.append(s)
    return out


def _asset_to_dataclass(asset_dict: Dict[str, Any]) -> Asset:
    assumptions_raw = asset_dict.get("assumptions")
    assumptions = None
    if isinstance(assumptions_raw, dict):
        try:
            assumptions = AssetAssumptions(
                tam_source=str(assumptions_raw.get("tam_source") or ""),
                tam_confidence=str(assumptions_raw.get("tam_confidence") or ""),
                margin_source=str(assumptions_raw.get("margin_source") or ""),
                timeline_source=str(assumptions_raw.get("timeline_source") or ""),
                evidence=str(assumptions_raw.get("evidence") or ""),
            )
        except Exception:
            assumptions = None

    indication = str(asset_dict.get("indication") or "").strip()
    if not indication:
        indication = ", ".join((asset_dict.get("conditions") or [])[:2])

    return Asset(
        asset_id=str(asset_dict.get("asset_id") or ""),
        company_ticker=str(asset_dict.get("company_ticker") or "").upper(),
        asset_name=str(asset_dict.get("asset_name") or ""),
        modality=str(asset_dict.get("modality") or "unknown"),
        indication=indication,
        phase=str(asset_dict.get("phase") or asset_dict.get("highest_phase") or "NA"),
        peak_sales_est=_safe_float(asset_dict.get("peak_sales_est"), 0.0),
        pos_base=_safe_float(asset_dict.get("pos_base"), 0.0),
        pos_adjusted=_safe_float(asset_dict.get("pos_adjusted"), 0.0),
        wacc=_safe_float(asset_dict.get("wacc"), 0.0),
        rnpv=_safe_float(asset_dict.get("rnpv"), 0.0),
        econ_share=_safe_float(asset_dict.get("econ_share"), 1.0),
        lead_trial_nct=asset_dict.get("lead_trial_nct"),
        trial_design_score=int(_safe_float(asset_dict.get("trial_design_score"), 0.0)) if asset_dict.get("trial_design_score") is not None else None,
        regulatory_designations=list(asset_dict.get("regulatory_designations") or []),
        geography=str(asset_dict.get("geography") or "Global"),
        commercial_rights=str(asset_dict.get("commercial_rights") or "Unknown"),
        milestones=list(asset_dict.get("milestones") or []),
        launch_year_est=int(_safe_float(asset_dict.get("launch_year_est"), 0)) if asset_dict.get("launch_year_est") else None,
        peak_sales_source=str(asset_dict.get("peak_sales_source") or "fallback"),
        confidence_score=str(asset_dict.get("confidence_score") or "Low"),
        royalty_rate=_safe_float(asset_dict.get("royalty_rate"), 0.0),
        profit_share=_safe_float(asset_dict.get("profit_share"), 0.0),
        territory_scope=str(asset_dict.get("territory_scope") or "Global"),
        yrs_to_approval=_safe_float(asset_dict.get("yrs_to_approval"), 0.0),
        conditions=list(asset_dict.get("conditions") or []),
        assumptions=assumptions,
    )


def _analyze_ticker(
    ticker: str,
    *,
    av_client: AlphaVantageClient,
    sec_client: SECClient,
    ct_client: ClinicalTrialsClient,
    fda_client: OpenFDAClient,
    config: Dict[str, Any],
    source_order: str,
    force_refresh: bool,
    cad: bool,
) -> Dict[str, Any]:
    symbol = str(ticker or "").strip().upper()
    generated_at = datetime.now(timezone.utc).isoformat()

    fin_raw = collect_financials(
        av_client,
        sec_client,
        symbol,
        source_order=source_order,
        force_refresh=force_refresh,
    )

    company_name = str((fin_raw.get("company") or {}).get("name") or symbol)
    cik = str((fin_raw.get("company") or {}).get("cik") or sec_client.get_cik(symbol) or "")
    fin_raw.setdefault("company", {})["cik"] = cik

    trials_bundle = collect_trials(ct_client, company_name, ticker=symbol)
    assets_raw = list(trials_bundle.get("assets") or [])

    alias_candidates = _flatten_asset_aliases(trials_bundle)
    fda_data = collect_regulatory(fda_client, company_name, alias_candidates)

    company_class = determine_class(
        fin_raw.get("financials") or {},
        assets_raw,
        approved_drug_count=int(fda_data.get("approved_drug_count") or 0),
    )

    est_wacc, _, _ = determine_wacc(
        company_class,
        _safe_float((fin_raw.get("market") or {}).get("beta"), 1.4),
        fin_raw.get("financials") or {},
        config,
    )

    evaluated_assets: List[Dict[str, Any]] = []
    for asset in assets_raw:
        evaluated = evaluate_asset(asset, est_wacc, config, company_ticker=symbol)
        # keep useful trial summary fields from raw asset map
        evaluated["status_counts"] = asset.get("status_counts") or {}
        evaluated["next_catalyst_date"] = asset.get("next_catalyst_date")
        evaluated["next_catalyst_importance"] = asset.get("next_catalyst_importance")
        evaluated_assets.append(evaluated)

    valuation_obj = evaluate_company(
        symbol,
        fin_raw.get("financials") or {},
        evaluated_assets,
        fda_data,
        market=fin_raw.get("market") or {},
        config=config,
    )
    valuation = valuation_obj.dict()

    risk_factors = generate_risk_factors(fin_raw.get("financials") or {}, evaluated_assets, valuation, fda_data)
    catalysts = extract_catalysts(evaluated_assets, fin_raw.get("financials") or {})

    market = dict(fin_raw.get("market") or {})
    market.setdefault("analyst_target", market.get("analyst_target_price"))

    fin = dict(fin_raw.get("financials") or {})
    fin.setdefault("avg_quarterly_burn", fin.get("quarterly_burn"))
    fin.setdefault("revenue_annual", fin.get("revenue_ttm"))

    pipeline = dict(trials_bundle.get("pipeline") or {})

    company = CompanyInfo(
        ticker=symbol,
        name=company_name,
        cik=cik,
        sector=str((fin_raw.get("company") or {}).get("sector") or ""),
        industry=str((fin_raw.get("company") or {}).get("industry") or ""),
        classification=company_class,
        description=str((fin_raw.get("company") or {}).get("description") or ""),
        website=str((fin_raw.get("company") or {}).get("website") or ""),
        exchange=str((fin_raw.get("company") or {}).get("exchange") or ""),
    )

    financials = Financials(
        cash=_safe_float(fin.get("cash"), 0.0),
        total_debt=_safe_float(fin.get("total_debt"), 0.0),
        shares_outstanding=_safe_float(fin.get("shares_outstanding"), _safe_float(market.get("shares_outstanding"), 0.0)),
        market_cap=_safe_float(market.get("market_cap"), 0.0),
        revenue_ttm=_safe_float(fin.get("revenue_ttm"), 0.0),
        revenue_annual=_safe_float(fin.get("revenue_annual"), 0.0),
        revenue_yoy_pct=fin.get("revenue_yoy_pct"),
        gross_profit_ttm=fin.get("gross_profit_ttm"),
        gross_margin_pct=fin.get("gross_margin_pct"),
        quarterly_burn=fin.get("quarterly_burn"),
        runway_quarters=fin.get("runway_quarters"),
        net_cash=fin.get("net_cash"),
        enterprise_value=fin.get("enterprise_value"),
    )

    asset_objs = [_asset_to_dataclass(a) for a in evaluated_assets]

    master = MasterOutput(
        meta={
            "ticker": symbol,
            "generated_at": generated_at,
            "currency": "CAD" if cad else "USD",
            "script_version": SCRIPT_VERSION,
            "report_type": "biotech",
            "data_sources": ["alphavantage", "sec_edgar", "clinicaltrials_gov", "openfda", "postgres"],
            "source_order": source_order,
        },
        company=company,
        market=market,
        financials=financials,
        pipeline=pipeline,
        assets=asset_objs,
        valuation=valuation_obj,
        risk_factors=risk_factors,
        catalysts=catalysts,
        fda=fda_data,
        source_audit=fin_raw.get("source_audit") or {},
    )

    payload = master.dict()
    # Extra compatibility/analysis fields.
    payload["asset_master"] = payload.get("assets", [])
    payload["valuation_assumptions"] = payload.get("valuation", {}).get("assumptions", [])
    payload.setdefault("bull_factors", [])

    return payload


def _build_history_row(payload: Dict[str, Any]) -> Dict[str, Any]:
    valuation = payload.get("valuation") or {}
    pipeline = payload.get("pipeline") or {}
    fin = payload.get("financials") or {}
    market = payload.get("market") or {}

    return {
        "run_ts": payload.get("meta", {}).get("generated_at"),
        "ticker": payload.get("meta", {}).get("ticker"),
        "company_class": valuation.get("company_class") or payload.get("company", {}).get("classification"),
        "method": valuation.get("method"),
        "intrinsic_per_share": valuation.get("intrinsic_per_share"),
        "current_price": market.get("price"),
        "upside_pct": valuation.get("upside_pct"),
        "asset_count": len(payload.get("assets") or []),
        "active_trials": len(pipeline.get("active_trials") or []),
        "runway_quarters": fin.get("runway_quarters"),
        "dilution_factor": valuation.get("dilution_factor"),
        "status": "ok",
    }


def main() -> int:
    if load_env is not None:
        try:
            load_env()
        except Exception:
            pass

    parser = argparse.ArgumentParser(description="BareMetal biotech quant collector")
    parser.add_argument("tickers", nargs="+", help="Ticker(s)")
    parser.add_argument("--av-key", default="", help="Alpha Vantage API key (optional if in .env)")
    parser.add_argument("--cad", action="store_true", help="Mark output currency as CAD")
    parser.add_argument("--source-order", default=os.getenv("QM_BAREMETAL_SOURCE_ORDER", "cache,db,vendor"), help="Data source order")
    parser.add_argument("--force-refresh", action="store_true", help="Force vendor refresh")
    parser.add_argument("--output", default=str(DEFAULT_OUT_DIR), help="Latest output JSON directory")
    parser.add_argument("--history-csv", default=str(DEFAULT_HISTORY_CSV), help="Append-only history CSV")
    parser.add_argument("--tape-parquet", default=str(DEFAULT_TAPE_PARQUET), help="Append-only tape parquet")
    args = parser.parse_args()

    out_dir = Path(args.output).expanduser().resolve()
    history_csv = Path(args.history_csv).expanduser().resolve()
    tape_parquet = Path(args.tape_parquet).expanduser().resolve()

    config = load_config()

    av_client = AlphaVantageClient(
        api_key=(args.av_key or os.getenv("ALPHA_VANTAGE_API_KEY") or os.getenv("ALPHAVANTAGE_API_KEY") or ""),
        cache_root=DEFAULT_AV_CACHE_DIR,
    )
    sec_client = SECClient()
    ct_client = ClinicalTrialsClient()
    fda_client = OpenFDAClient()

    ok = 0
    failed = 0
    for ticker in args.tickers:
        symbol = str(ticker or "").strip().upper()
        if not symbol:
            continue
        try:
            payload = _analyze_ticker(
                symbol,
                av_client=av_client,
                sec_client=sec_client,
                ct_client=ct_client,
                fda_client=fda_client,
                config=config,
                source_order=args.source_order,
                force_refresh=bool(args.force_refresh),
                cad=bool(args.cad),
            )

            latest_path = out_dir / f"{symbol}_data_latest.json"
            _atomic_write_json(payload, latest_path)

            history_row = _build_history_row(payload)
            _append_history_csv(history_csv, history_row)
            _append_tape_parquet(tape_parquet, history_row)

            print(f"[OK] {symbol} -> {latest_path}")
            ok += 1
        except Exception as exc:
            failed += 1
            print(f"[FAIL] {symbol}: {exc}")

    print(f"done: ok={ok} failed={failed}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
