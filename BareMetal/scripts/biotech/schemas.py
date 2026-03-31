from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class ValuationAssumption:
    parameter: str
    value: Any
    source: str
    confidence: str
    evidence: str = ""


@dataclass
class AssetAssumptions:
    tam_source: str
    tam_confidence: str
    margin_source: str
    timeline_source: str
    evidence: str


@dataclass
class Asset:
    asset_id: str
    company_ticker: str
    asset_name: str
    modality: str
    indication: str
    phase: str
    peak_sales_est: float = 0.0
    pos_base: float = 0.0
    pos_adjusted: float = 0.0
    wacc: float = 0.10
    rnpv: float = 0.0
    econ_share: float = 1.0
    lead_trial_nct: Optional[str] = None
    trial_design_score: Optional[int] = None
    regulatory_designations: List[str] = field(default_factory=list)
    geography: str = "Global"
    commercial_rights: str = "Unknown"
    milestones: List[Dict[str, Any]] = field(default_factory=list)
    launch_year_est: Optional[int] = None
    peak_sales_source: str = "fallback"
    confidence_score: str = "Low"
    royalty_rate: float = 0.0
    profit_share: float = 0.0
    territory_scope: str = "Global"
    yrs_to_approval: float = 0.0
    conditions: List[str] = field(default_factory=list)
    assumptions: Optional[AssetAssumptions] = None


@dataclass
class ValuationOutput:
    method: str
    intrinsic_per_share: float
    equity_value: float
    scenarios: Dict[str, Any]
    monte_carlo: Dict[str, Any]
    assumptions: List[ValuationAssumption]
    method_label: str = ""
    company_class: str = ""
    cash_floor_per_share: float = 0.0
    upside_pct: Optional[float] = None
    wacc: float = 0.0
    rf_rate: float = 0.0
    beta_used: float = 1.0
    net_cash: float = 0.0
    pv_burn: float = 0.0
    dilution_factor: float = 1.0
    total_pipeline_rnpv: float = 0.0
    asset_rnpvs: List[Dict[str, Any]] = field(default_factory=list)
    dcf: Dict[str, Any] = field(default_factory=dict)
    signal_score: Dict[str, Any] = field(default_factory=dict)

    def dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class CompanyInfo:
    ticker: str
    name: str
    sector: str
    industry: str
    classification: str
    cik: Optional[str] = None
    description: str = ""
    website: str = ""
    exchange: str = ""


@dataclass
class Financials:
    cash: float = 0.0
    total_debt: float = 0.0
    shares_outstanding: float = 0.0
    market_cap: float = 0.0
    revenue_ttm: float = 0.0
    revenue_annual: float = 0.0
    revenue_yoy_pct: Optional[float] = None
    gross_profit_ttm: Optional[float] = None
    gross_margin_pct: Optional[float] = None
    quarterly_burn: Optional[float] = None
    runway_quarters: Optional[float] = None
    net_cash: Optional[float] = None
    enterprise_value: Optional[float] = None


@dataclass
class MasterOutput:
    meta: Dict[str, Any]
    company: CompanyInfo
    market: Dict[str, Any]
    financials: Financials
    pipeline: Dict[str, Any]
    assets: List[Asset]
    valuation: ValuationOutput
    risk_factors: List[Dict[str, Any]]
    catalysts: List[Dict[str, Any]]
    fda: Dict[str, Any] = field(default_factory=dict)
    source_audit: Dict[str, Any] = field(default_factory=dict)

    def dict(self) -> Dict[str, Any]:
        return asdict(self)
